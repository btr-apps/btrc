#include "../Shim/ShimBuiltinNames.h"
#include "Win32ShimPrivate.h"
#include "../Shim/Menu.h"

enum { TRACK_POPUP = WM_APP + 0x351 };
static BtrcShimMenu *bar, *popup;

static void performStandardEdit(int action) {
    HWND focused = GetFocus();
    if (!focused) return;
    if (action == 1) { SendMessageW(focused, WM_CUT, 0u, 0); }
    else if (action == 2) { SendMessageW(focused, WM_COPY, 0u, 0); }
    else if (action == 3) { SendMessageW(focused, WM_PASTE, 0u, 0); }
    else if (action == 4) { SendMessageW(focused, EM_SETSEL, 0u, (LPARAM)-1); }
}

static int virtualKey(const char *key) {
    if (!*key) return 0;
    if (!key[1]) {
        SHORT code = VkKeyScanW((wchar_t)(unsigned char)*key);
        return code == -1 ? 0 : LOBYTE(code);
    }
    static const struct { const char *name; int code; } named[] = {
        {"Escape", VK_ESCAPE}, {"Enter", VK_RETURN}, {"Space", VK_SPACE}, {"Tab", VK_TAB}, {"Backspace", VK_BACK},
        {"Delete", VK_DELETE}, {"PageUp", VK_PRIOR}, {"PageDown", VK_NEXT}, {"Home", VK_HOME}, {"End", VK_END},
        {"Left", VK_LEFT}, {"Right", VK_RIGHT}, {"Up", VK_UP}, {"Down", VK_DOWN}
    };
    for (size_t i = 0; i < sizeof named / sizeof named[0]; i++) if (!strcmp(key, named[i].name)) return named[i].code;
    return 0;
}

static void *winMenuCreate(bool isBar, bool root, int token) {
    HMENU menu = root && isBar ? CreateMenu() : CreatePopupMenu();
    if (menu && isBar) {
        MENUINFO info = {.cbSize = sizeof info, .fMask = MIM_STYLE | MIM_MENUDATA,
                        .dwStyle = MNS_NOTIFYBYPOS, .dwMenuData = (ULONG_PTR)token};
        if (!SetMenuInfo(menu, &info)) { DestroyMenu(menu); return NULL; }
    }
    return menu;
}

static bool winMenuAppend(void *menu, const BtrcShimMenuItem *row, wchar_t *text,
                          void *child, unsigned command, bool isBar) {
    if (!text) return AppendMenuW(menu, MF_SEPARATOR, 0, NULL) != 0;
    UINT flags = MF_STRING | (row->enabled ? MF_ENABLED : MF_GRAYED) | (row->checked ? MF_CHECKED : MF_UNCHECKED);
    if (child) flags |= MF_POPUP;
    if (!AppendMenuW(menu, flags, child ? (UINT_PTR)child : command, text)) return false;
    if (!isBar || child) return true;
    intptr_t payload = row->kind == BTRC_MENU_STANDARD_EDIT ? -(intptr_t)row->id : (intptr_t)row->id;
    MENUITEMINFOW info = {.cbSize = sizeof info, .fMask = MIIM_DATA, .dwItemData = (ULONG_PTR)payload};
    return SetMenuItemInfoW(menu, (UINT)(GetMenuItemCount(menu)-1), TRUE, &info) != 0;
}

static void *winMenuShortcutStorage(int count) { return calloc((size_t)count, sizeof(ACCEL)); }

static void winMenuShortcut(void *storage, int slot, int key, unsigned modifiers) {
    ACCEL *entries = storage;
    BYTE flags = FVIRTKEY | ((modifiers & BTRC_SHIM_MOD_SHIFT) ? FSHIFT : 0) |
        ((modifiers & BTRC_SHIM_MOD_CTRL) ? FCONTROL : 0) | ((modifiers & BTRC_SHIM_MOD_ALT) ? FALT : 0);
    entries[slot] = (ACCEL){flags, (WORD)key, (WORD)(slot + 1)};
}

static void *winMenuAccelerators(void *storage, int count) { return CreateAcceleratorTableW(storage, count); }

static bool winMenuPost(void *window, int token, double x, double y, int *left, int *top) {
    double scale = btrcWinScale(window);
    POINT point = {(LONG)(x * scale), (LONG)(y * scale)};
    if (!ClientToScreen(window, &point)) return false;
    *left = point.x;
    *top = point.y;
    return PostMessageW(window, TRACK_POPUP, (WPARAM)token, 0) != 0;
}

#include "Win32MenusPolicy.generated.h"

bool btrcWinMenuAttach(HWND window) { return winMenuAttach(bar, window); }
void btrcWinMenuDetach(HWND window) { winMenuDetach(bar, window); }
bool btrcShimHasContextMenus(void) { return true; }
bool btrcShimHasMenuBar(void) { return true; }

bool btrcShimMenuPresent(BtrcShimMenu *tree, BtrcShimWindow *window, double x, double y) {
    return winMenuPresent(&bar, &popup, tree, window, x, y);
}

void btrcShimMenuDismiss(BtrcShimMenu *tree) { winMenuDismiss(&bar, &popup, tree); }

bool btrcWinMenuMessage(HWND window, UINT message, WPARAM w, LPARAM l) {
    if (message == TRACK_POPUP) {
        BtrcShimMenu *tree = popup;
        if (tree && (int)w == tree->token) {
            WinMenu *native = tree->platform;
            UINT id = (UINT)TrackPopupMenuEx(native->popup, TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON,
                                            native->x, native->y, window, NULL);
            winMenuTrack(&popup, tree, id);
        }
        return true;
    }
    if (!bar) return false;
    if (message == WM_MENUCOMMAND) {
        MENUINFO owner = {.cbSize = sizeof owner, .fMask = MIM_MENUDATA};
        MENUITEMINFOW info = {.cbSize = sizeof info, .fMask = MIIM_DATA | MIIM_STATE};
        if (GetMenuInfo((HMENU)l, &owner) && owner.dwMenuData == (ULONG_PTR)bar->token &&
            GetMenuItemInfoW((HMENU)l, (UINT)w, TRUE, &info) && info.dwItemData && !(info.fState & MFS_DISABLED)) {
            intptr_t payload = (intptr_t)info.dwItemData;
            if (payload < 0) { performStandardEdit((int)(-payload)); }
            else { winMenuEvent(bar->token, (int)payload); }
            return true;
        }
    } else if (message == WM_COMMAND && HIWORD(w) == 1 && !l) {
        return winMenuCommand(bar, LOWORD(w));
    }
    return false;
}

bool btrcWinMenuShortcut(MSG *message) {
    if (!bar || (message->message != WM_KEYDOWN && message->message != WM_SYSKEYDOWN)) return false;
    HWND window = GetAncestor(message->hwnd, GA_ROOT);
    if (!winMenuFind(bar, window)) return false;
    WinMenu *native = bar->platform;
    unsigned modifiers = btrcShimModState();
    if (!(modifiers & BTRC_SHIM_MOD_GUI)) return native->shortcuts && TranslateAcceleratorW(window, native->shortcuts, message);
    return winMenuChord(bar, modifiers, message->wParam);
}
