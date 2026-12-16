#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#include "Win32Tray.h"
#include <windows.h>
#include <shellapi.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#define BTRC_TRAY_MSG (WM_APP + 1)
#define BTRC_STATUS_ITEM_MSG (WM_APP + 2)
#define BTRC_STATUS_ITEM_CHOOSE (WM_APP + 3)

struct TrayNativeRow;
static unsigned short* trayWide(const char* text);
static void* trayNewHost(void* owner, bool simple);
static void trayFreeHost(void* context);
static bool trayNotify(void* context, bool show);
static bool trayNativeTip(void* context, const unsigned short* text, bool shown);
static bool trayPathIcon(void* context, const char* path, bool shown);
static bool trayPixelIcon(void* context, const unsigned char* source, int width, int height, bool symbol, bool shown);
static void* trayNewMenu(void);
static void trayDeleteMenu(void* handle);
static bool trayAppend(void* handle, void* submenu, int command, const char* label, bool enabled, bool checked);
static int trayMenuSize(void* handle);
static bool trayRead(void* handle, int position, bool title, struct TrayNativeRow* row);
static int trayPopup(void* context, void* handle);
static void trayCancel(void* context);
static void trayChosen(void* context, int id);
static void trayPerform(void* context, int command);
static void trayWait(int milliseconds);
static int trayDispatch(void);

#include "Win32TrayPolicy.generated.h"

_Static_assert((int)TRAY_ACTION == (int)BTRC_WIN32_STATUS_ROW_ACTION &&
	(int)TRAY_SEPARATOR == (int)BTRC_WIN32_STATUS_ROW_SEPARATOR &&
	(int)TRAY_OPEN == (int)BTRC_WIN32_STATUS_ROW_OPEN_SUBMENU &&
	(int)TRAY_CLOSE == (int)BTRC_WIN32_STATUS_ROW_CLOSE_SUBMENU, "Tray row kinds");

typedef struct WinTrayHost {
	void* owner;
	NOTIFYICONDATAW nid;
	HICON customIcon;
	UINT taskbarCreated;
	int token;
	BtrcWin32StatusItemChosenFn chosen;
} WinTrayHost;

static unsigned short* trayWide(const char* text) {
	if (text == NULL) { text = ""; }
	int needed = MultiByteToWideChar(CP_UTF8, 0, text, -1, NULL, 0);
	if (needed <= 0) { return NULL; }
	wchar_t* wide = calloc((size_t)needed, sizeof *wide);
	if (wide != NULL && !MultiByteToWideChar(CP_UTF8, 0, text, -1, wide, needed)) {
		free(wide);
		return NULL;
	}
	return wide;
}

static char* trayNarrow(const wchar_t* text) {
	int needed = WideCharToMultiByte(CP_UTF8, 0, text, -1, NULL, 0, NULL, NULL);
	if (needed <= 0) { return NULL; }
	char* bytes = malloc((size_t)needed);
	if (bytes != NULL && !WideCharToMultiByte(CP_UTF8, 0, text, -1, bytes, needed, NULL, NULL)) {
		free(bytes);
		return NULL;
	}
	return bytes;
}

static LRESULT CALLBACK trayWindow(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
	WinTrayHost* host = (WinTrayHost*)GetWindowLongPtrW(hwnd, GWLP_USERDATA);
	if (host == NULL) { return DefWindowProcW(hwnd, msg, wp, lp); }
	if (host->nid.uCallbackMessage == BTRC_TRAY_MSG) {
		if (msg == BTRC_TRAY_MSG) {
			UINT event = LOWORD(lp);
			if (event == WM_LBUTTONUP || event == WM_RBUTTONUP || event == WM_CONTEXTMENU) {
				trayClick(host->owner, event == WM_LBUTTONUP);
			}
			return 0;
		}
		return DefWindowProcW(hwnd, msg, wp, lp);
	}
	BtrcWin32StatusItem* item = host->owner;
	if (msg == BTRC_STATUS_ITEM_MSG) {
		UINT event = LOWORD(lp);
		if (event == WM_LBUTTONUP || event == WM_RBUTTONUP || event == WM_CONTEXTMENU || event == NIN_KEYSELECT) {
			trayShowMenu(item);
		}
		return 0;
	}
	if (msg == BTRC_STATUS_ITEM_CHOOSE) {
		trayChoose(item, item->state.menu, (unsigned int)wp);
		return 0;
	}
	if (msg == WM_SETTINGCHANGE && lp != 0 && wcscmp((const wchar_t*)lp, L"ImmersiveColorSet") == 0) {
		trayDrawSymbol(item);
		return 0;
	}
	if (host->taskbarCreated != 0u && msg == host->taskbarCreated) {
		trayRestore(item);
		return 0;
	}
	return DefWindowProcW(hwnd, msg, wp, lp);
}

static void* trayNewHost(void* owner, bool simple) {
	WNDCLASSW wc = {0};
	wc.lpfnWndProc = trayWindow;
	wc.hInstance = GetModuleHandleW(NULL);
	wc.lpszClassName = simple ? L"BtrcWin32TrayHostWindow" : L"BtrcWin32StatusItemWindow";
	if (!RegisterClassW(&wc) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) { return NULL; }
	WinTrayHost* host = calloc(1, sizeof *host);
	if (host == NULL) { return NULL; }
	/* A message-only window cannot receive the TaskbarCreated broadcast. */
	HWND hwnd = CreateWindowExW(simple ? 0u : WS_EX_TOOLWINDOW, wc.lpszClassName, simple ? L"BtrcTray" : L"",
		simple ? 0u : WS_POPUP, 0, 0, 0, 0, simple ? HWND_MESSAGE : NULL, NULL, wc.hInstance, NULL);
	if (hwnd == NULL) { free(host); return NULL; }
	host->owner = owner;
	if (!simple) { host->taskbarCreated = RegisterWindowMessageW(L"TaskbarCreated"); }
	host->nid.cbSize = sizeof host->nid;
	host->nid.hWnd = hwnd;
	host->nid.uID = 1u;
	host->nid.uCallbackMessage = simple ? BTRC_TRAY_MSG : BTRC_STATUS_ITEM_MSG;
	host->nid.hIcon = LoadIconW(NULL, IDI_APPLICATION);
	SetWindowLongPtrW(hwnd, GWLP_USERDATA, (LONG_PTR)host);
	return host;
}

BtrcWin32StatusItem* btrcWin32StatusItemCreate(int token, BtrcWin32StatusItemChosenFn chosen) {
	BtrcWin32StatusItem* item = calloc(1, sizeof *item);
	if (item == NULL) { return NULL; }
	WinTrayHost* host = trayNewHost(item, false);
	if (host == NULL) { free(item); return NULL; }
	host->token = token;
	host->chosen = chosen;
	item->state.host = host;
	return item;
}

static void trayFreeHost(void* context) {
	WinTrayHost* host = context;
	SetWindowLongPtrW(host->nid.hWnd, GWLP_USERDATA, 0);
	DestroyWindow(host->nid.hWnd);
	if (host->customIcon != NULL) { DestroyIcon(host->customIcon); }
	free(host);
}

static bool trayNotify(void* context, bool show) {
	WinTrayHost* host = context;
	host->nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP;
	return Shell_NotifyIconW(show ? NIM_ADD : NIM_DELETE, &host->nid) == TRUE;
}

static bool trayNativeTip(void* context, const unsigned short* text, bool shown) {
	WinTrayHost* host = context;
	trayCopyTip(host->nid.szTip, sizeof host->nid.szTip / sizeof host->nid.szTip[0], text);
	host->nid.uFlags = NIF_TIP;
	return !shown || Shell_NotifyIconW(NIM_MODIFY, &host->nid) == TRUE;
}

static void trayWait(int milliseconds) {
	MsgWaitForMultipleObjects(0, NULL, FALSE, (DWORD)milliseconds, QS_ALLINPUT);
}

static int trayDispatch(void) {
	MSG msg;
	if (!PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) { return 0; }
	if (msg.message == WM_QUIT) { return -1; }
	TranslateMessage(&msg);
	DispatchMessageW(&msg);
	return 1;
}

static void* trayNewMenu(void) { return CreatePopupMenu(); }
static void trayDeleteMenu(void* handle) { DestroyMenu(handle); }
static int trayMenuSize(void* handle) { return GetMenuItemCount(handle); }

static bool trayAppend(void* handle, void* submenu, int command, const char* label, bool enabled, bool checked) {
	if (submenu == NULL && command == 0) { return AppendMenuW(handle, MF_SEPARATOR, 0u, NULL) != 0; }
	wchar_t* text = trayWide(label);
	if (text == NULL) { return false; }
	UINT flags = MF_STRING | (enabled ? MF_ENABLED : MF_GRAYED) | (checked ? MF_CHECKED : MF_UNCHECKED);
	if (submenu != NULL) { flags |= MF_POPUP; }
	bool appended = AppendMenuW(handle, flags, submenu != NULL ? (UINT_PTR)submenu : (UINT_PTR)command, text) != 0;
	free(text);
	return appended;
}

static bool trayRead(void* handle, int position, bool title, TrayNativeRow* row) {
	MENUITEMINFOW info = {0};
	info.cbSize = sizeof info;
	info.fMask = MIIM_FTYPE | MIIM_STATE | MIIM_ID | MIIM_SUBMENU | (title ? MIIM_STRING : 0u);
	if (!GetMenuItemInfoW(handle, (UINT)position, TRUE, &info)) { return false; }
	row->separator = (info.fType & MFT_SEPARATOR) != 0u;
	row->enabled = (info.fState & (MFS_GRAYED | MFS_DISABLED)) == 0u;
	row->checked = (info.fState & MFS_CHECKED) != 0u;
	row->command = info.wID;
	row->submenu = info.hSubMenu;
	if (!title || row->separator) { return true; }
	if (info.cch == UINT_MAX) { return false; }
	info.cch++;
	info.fMask = MIIM_STRING;
	info.dwTypeData = calloc((size_t)info.cch, sizeof(wchar_t));
	if (info.dwTypeData == NULL) { return false; }
	if (GetMenuItemInfoW(handle, (UINT)position, TRUE, &info)) { row->title = trayNarrow(info.dwTypeData); }
	free(info.dwTypeData);
	return row->title != NULL;
}

static int trayPopup(void* context, void* handle) {
	WinTrayHost* host = context;
	POINT point;
	if (!GetCursorPos(&point)) { return 0; }
	SetForegroundWindow(host->nid.hWnd);
	int command = (int)TrackPopupMenuEx(handle, TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON, point.x, point.y, host->nid.hWnd, NULL);
	PostMessageW(host->nid.hWnd, WM_NULL, 0, 0);
	return command;
}

static void trayCancel(void* context) {
	WinTrayHost* host = context;
	SendMessageW(host->nid.hWnd, WM_CANCELMODE, 0, 0);
}

static void trayChosen(void* context, int id) {
	WinTrayHost* host = context;
	if (host->chosen != NULL) { host->chosen(host->token, id); }
}

static void trayPerform(void* context, int command) {
	WinTrayHost* host = context;
	SendMessageW(host->nid.hWnd, BTRC_STATUS_ITEM_CHOOSE, (WPARAM)command, 0);
}

static bool traySetIcon(WinTrayHost* host, HICON custom, bool shown) {
	HICON previous = host->customIcon;
	host->customIcon = custom;
	host->nid.hIcon = custom != NULL ? custom : LoadIconW(NULL, IDI_APPLICATION);
	host->nid.uFlags = NIF_ICON;
	bool changed = !shown || Shell_NotifyIconW(NIM_MODIFY, &host->nid) == TRUE;
	if (previous != NULL) { DestroyIcon(previous); }
	return changed;
}

static bool trayPathIcon(void* context, const char* path, bool shown) {
	HICON icon = NULL;
	if (path != NULL && path[0] != '\0') {
		wchar_t* wide = trayWide(path);
		if (wide != NULL) {
			icon = (HICON)LoadImageW(NULL, wide, IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE);
			free(wide);
		}
	}
	return traySetIcon(context, icon, shown);
}

/* The taskbar's own theme, which can differ from the apps' theme. */
static bool trayTaskbarIsLight(void) {
	DWORD value = 0;
	DWORD size = sizeof(value);
	return RegGetValueW(HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize", L"SystemUsesLightTheme", RRF_RT_REG_DWORD, NULL, &value, &size) == ERROR_SUCCESS && value != 0;
}

static bool trayPixelIcon(void* context, const unsigned char* source, int width, int height, bool symbol, bool shown) {
	if (source == NULL) { return traySetIcon(context, NULL, shown); }
	BITMAPV5HEADER header;
	memset(&header, 0, sizeof(header));
	header.bV5Size = sizeof(header);
	header.bV5Width = width;
	header.bV5Height = -height;
	header.bV5Planes = 1;
	header.bV5BitCount = 32;
	header.bV5Compression = BI_BITFIELDS;
	header.bV5RedMask = 0x00ff0000u;
	header.bV5GreenMask = 0x0000ff00u;
	header.bV5BlueMask = 0x000000ffu;
	header.bV5AlphaMask = 0xff000000u;
	void* bits = NULL;
	HDC screen = GetDC(NULL);
	HBITMAP color = CreateDIBSection(screen, (const BITMAPINFO*)&header, DIB_RGB_COLORS, &bits, NULL, 0u);
	ReleaseDC(NULL, screen);
	if (color == NULL || bits == NULL) {
		if (color != NULL) { DeleteObject(color); }
		return false;
	}
	HBITMAP mask = CreateBitmap(width, height, 1u, 1u, NULL);
	if (mask == NULL) { DeleteObject(color); return false; }
	trayDrawPixels(bits, source, width * height, symbol, symbol && trayTaskbarIsLight());
	ICONINFO info;
	memset(&info, 0, sizeof(info));
	info.fIcon = TRUE;
	info.hbmMask = mask;
	info.hbmColor = color;
	HICON icon = CreateIconIndirect(&info);
	DeleteObject(color);
	DeleteObject(mask);
	return icon != NULL && traySetIcon(context, icon, shown);
}
