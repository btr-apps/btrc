/* Call the linked-in Win32 toolkit directly. */
#include "../../../../../../src/stdlib/UI/Native/Shim/ShimBuiltinNames.h"
#include "Windows/Win32ShimPrivate.h"
#include "Shim/Menu.h"
#include "Shim/ShimViews.h"
#include "../../../conformance/probes/windows/Win32Input.c"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

/* Supply two contacts at the boundary where Win32 reads a pointer frame.
 * The toolkit does the coordinate conversion, deduplication and queuing.
 * No desktop pointer or physical touch device is involved. */
static POINTER_TOUCH_INFO contacts[2];
static unsigned queries, reads;

static BOOL WINAPI readContacts(UINT32 id, UINT32 *count, POINTER_TOUCH_INFO *out) {
    assert(id == contacts[0].pointerInfo.pointerId);
    if (out == NULL) {
        queries++;
        *count = 2;
        return TRUE;
    }
    assert(*count == 2);
    reads++;
    memcpy(out, contacts, sizeof contacts);
    return TRUE;
}

static void frame(BtrcShimWindow *window, UINT32 number, POINTER_FLAGS flags, unsigned phase, bool accepted) {
    POINT origin = {0, 0};
    assert(ClientToScreen(window->handle, &origin));
    LONG offset = number == 1 ? 0 : 8;
    for (unsigned i = 0; i < 2; i++) {
        POINTER_INFO *p = &contacts[i].pointerInfo;
        p->pointerType = PT_TOUCH;
        p->pointerId = 17 + i;
        p->frameId = number;
        p->hwndTarget = window->handle;
        p->pointerFlags = flags;
        p->ptPixelLocation = (POINT){origin.x + 40 + (LONG)i * 40 + offset, origin.y + 40};
        p->dwTime = GetTickCount();
    }
    queries = reads = 0;
    /* Windows sends a notification for each pointer in the same frame. */
    btrcWinReadTouchFrame(window, &contacts[0].pointerInfo, readContacts);
    btrcWinReadTouchFrame(window, &contacts[1].pointerInfo, readContacts);
    assert(queries == 1 && reads == 1);
    double scale = btrcWinScale(window->handle);
    unsigned seen = 0;
    BtrcShimEvent event;
    while (btrcShimPollEvent(&event)) {
        if (event.type != BTRC_SHIM_EVENT_TOUCH) continue;
        assert(accepted && seen < 2);
        assert(event.window == window->id && event.touchKind == BTRC_SHIM_TOUCH_DIRECT);
        assert(event.touchId == 17 + seen && event.touchPhase == phase);
        assert(event.touchRemaining == 1 - seen);
        assert(event.touchWidth == window->width && event.touchHeight == window->height);
        assert(fabs(event.x * scale - (40.0 + seen * 40.0 + offset)) < 0.001);
        assert(fabs(event.y * scale - 40.0) < 0.001);
        seen++;
    }
    assert(seen == (accepted ? 2u : 0u));
}

static bool rejectSecond(const BtrcShimEvent *event) {
    return event->type != BTRC_SHIM_EVENT_TOUCH || event->touchId != 18;
}

/* Exercise the keyboard route with the two focus reports a covered window
 * can receive. Keep the controls offscreen and never take desktop focus. */
static void coveredKeyboard(HWND unrelated) {
    DWORD thread = GetCurrentThreadId();
    HINSTANCE instance = GetModuleHandleW(NULL);
    selected = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, L"Static", L"", WS_POPUP,
        GetSystemMetrics(SM_XVIRTUALSCREEN) - 200, 0, 150, 80, NULL, NULL, instance, NULL);
    assert(selected);
    HWND edit = CreateWindowW(L"Edit", L"", WS_CHILD | WS_VISIBLE, 0, 0, 120, 30, selected, NULL, instance, NULL);
    HWND combo = CreateWindowW(L"ComboBox", L"", WS_CHILD | WS_VISIBLE | CBS_DROPDOWNLIST,
        0, 40, 120, 100, selected, NULL, instance, NULL);
    assert(edit && combo);
    ShowWindow(selected, SW_SHOWNOACTIVATE);
    focusFallback = clickedControl(edit, selected);
    assert(keyboardRecipient(thread, selected) == edit);
    assert(keyboardRecipient(thread, NULL) == edit);
    focusFallback = clickedControl(combo, NULL);
    assert(keyboardRecipient(thread, selected) == combo);
    assert(keyboardRecipient(thread, NULL) == combo);
    assert(keyboardRecipient(thread, edit) == edit);
    assert(keyboardRecipient(thread, unrelated) == NULL);
    EnableWindow(combo, FALSE);
    assert(keyboardRecipient(thread, selected) == selected);
    assert(DestroyWindow(selected));
    selected = focusFallback = NULL;
}

typedef struct PlacementMessages {
    unsigned positions, moves, sizes, metrics;
} PlacementMessages;

static LRESULT CALLBACK observePlacement(HWND handle, UINT message, WPARAM w, LPARAM l, UINT_PTR id, DWORD_PTR data) {
    (void)id;
    PlacementMessages *seen = (PlacementMessages *)data;
    if (message == WM_WINDOWPOSCHANGING) {
        const WINDOWPOS *position = (const WINDOWPOS *)l;
        seen->positions++;
        if (!(position->flags & SWP_NOMOVE)) seen->moves++;
        if (!(position->flags & SWP_NOSIZE)) seen->sizes++;
    }
    if (message == CB_GETITEMHEIGHT || message == CB_SETITEMHEIGHT) seen->metrics++;
    return DefSubclassProc(handle, message, w, l);
}

static void place(BtrcShimWindow *window, BtrcShimControl *fill, BtrcShimControl *combo, int x, bool clip, bool reverse) {
    btrcShimWindowBeginPlacement(window);
    for (int index = 0; index < 2; index++) {
        if ((index == 0) != reverse) {
            btrcShimWindowPlace(window, fill, x, 12, 96, 72, x, 12, clip ? 64 : 96, 72);
            if (clip) btrcShimWindowPlaceHole(window, x + 8, 20, 16, 16, 0, 0, 320, 240);
        } else {
            btrcShimWindowPlace(window, combo, 32, 32, 144, 32, 0, 0, 320, 240);
        }
    }
    btrcShimWindowEndPlacement(window);
}

/* Observe actual control messages. A repeated placement touches neither
 * HWND. Scrolling one unclipped child moves it without another resize. */
static void controlMovement(BtrcShimWindow *window) {
    BtrcShimControl *fill = btrcShimFillCreate(21), *combo = btrcShimSelectCreate(22);
    assert(fill && combo);
    HWND panel = btrcWinControlHandle(fill), list = btrcWinControlHandle(combo);
    PlacementMessages panelMessages = {0}, listMessages = {0};
    assert(SetWindowSubclass(panel, observePlacement, 1, (DWORD_PTR)&panelMessages));
    assert(SetWindowSubclass(list, observePlacement, 1, (DWORD_PTR)&listMessages));
    place(window, fill, combo, 12, false, false);
    double scale = btrcWinScale(window->handle);
    assert(GetWindow(panel, GW_HWNDPREV) == list && listMessages.metrics > 0);
    RECT comboRect;
    assert(GetWindowRect(list, &comboRect));
    assert(comboRect.bottom - comboRect.top >= (LONG)(32 * scale + 0.5) - 2);
    panelMessages = listMessages = (PlacementMessages){0};
    place(window, fill, combo, 12, false, false);
    assert(panelMessages.positions == 0 && listMessages.positions == 0 && listMessages.metrics == 0);
    place(window, fill, combo, 48, false, false);
    assert(panelMessages.positions == 1 && panelMessages.moves == 1 && panelMessages.sizes == 0);
    assert(listMessages.positions == 0 && listMessages.metrics == 0);
    RECT actual;
    assert(GetWindowRect(panel, &actual));
    MapWindowPoints(NULL, window->handle, (POINT *)&actual, 2);
    assert(actual.left == (LONG)(48 * scale + 0.5));
    place(window, fill, combo, 48, true, false);
    assert(listMessages.positions == 0 && listMessages.metrics == 0);
    HRGN region = CreateRectRgn(0, 0, 0, 0);
    assert(region && GetWindowRgn(panel, region) == COMPLEXREGION);
    assert(!PtInRegion(region, (int)(16 * scale), (int)(16 * scale)));
    assert(PtInRegion(region, (int)(48 * scale), (int)(16 * scale)));
    assert(!PtInRegion(region, (int)(80 * scale), (int)(16 * scale)));
    place(window, fill, combo, 48, false, true);
    assert(GetWindow(list, GW_HWNDPREV) == panel);
    assert(GetWindowRgn(panel, region) == SIMPLEREGION);
    DeleteObject(region);
    /* An external z-order change also needs repair. */
    assert(SetWindowPos(list, HWND_TOP, 0, 0, 0, 0, SWP_NOACTIVATE | SWP_NOSIZE | SWP_NOMOVE));
    place(window, fill, combo, 48, false, true);
    assert(GetWindow(list, GW_HWNDPREV) == panel && listMessages.metrics == 0);
    btrcShimWindowBeginPlacement(window);
    btrcShimWindowEndPlacement(window);
    assert(GetParent(panel) == btrcWinNurseryWindow() && GetParent(list) == btrcWinNurseryWindow());
    place(window, fill, combo, 48, false, false);
    assert(GetParent(panel) == window->handle && GetWindow(panel, GW_HWNDPREV) == list);
    RemoveWindowSubclass(panel, observePlacement, 1);
    RemoveWindowSubclass(list, observePlacement, 1);
    btrcShimControlDestroy(combo);
    btrcShimControlDestroy(fill);
}

/* A GPU hole follows a nested tab view when that view moves out of the
 * surrounding page, even if the page's own frame did not change. */
static void moveNestedView(BtrcShimWindow *window) {
    BtrcShimControl *outer = btrcShimTabsCreate(31, BTRC_SHIM_TABS_PAGES);
    BtrcShimControl *inner = btrcShimTabsCreate(32, BTRC_SHIM_TABS_PAGES);
    assert(outer && inner);
    BtrcShimControl *page = btrcShimTabsInsert(outer, 0, 1, "Outer", "", false);
    BtrcShimControl *nested = btrcShimTabsInsert(inner, 0, 2, "Inner", "", false);
    assert(page && nested);
    btrcShimWindowBeginPlacement(window);
    btrcShimWindowPlace(window, outer, 0, 0, 300, 220, 0, 0, 300, 220);
    btrcShimWindowEndPlacement(window);
    btrcShimHostBeginPlacement(page);
    btrcShimHostPlace(page, inner, 8, 8, 180, 140, 0, 0, 300, 180);
    btrcShimHostEndPlacement(page);
    btrcShimHostBeginPlacement(nested);
    btrcShimHostPlaceHole(nested, 16, 12, 64, 48, 0, 0, 180, 90);
    btrcShimHostEndPlacement(nested);
    HRGN region = CreateRectRgn(0, 0, 0, 0);
    assert(region && GetWindowRgn(btrcWinControlHandle(outer), region) == COMPLEXREGION);
    btrcShimWindowBeginPlacement(window);
    btrcShimWindowPlace(window, outer, 0, 0, 300, 220, 0, 0, 300, 220);
    btrcShimWindowPlace(window, inner, 8, 8, 180, 140, 0, 0, 300, 180);
    btrcShimWindowEndPlacement(window);
    assert(GetWindowRgn(btrcWinControlHandle(outer), region) == SIMPLEREGION);
    assert(GetWindowRgn(btrcWinControlHandle(inner), region) == COMPLEXREGION);
    DeleteObject(region);
    bool outerHostExposed = false;
    BtrcShimEvent event;
    while (btrcShimPollEvent(&event)) {
        if (event.type == BTRC_SHIM_EVENT_HOST_RESIZED && event.control == 31u && event.data1 == 1 && event.data2 == 1 && event.wheelY > 0.0f && event.x > 0.0f && event.y > 0.0f) {
            outerHostExposed = true;
        }
    }
    assert(outerHostExposed);
    btrcShimControlDestroy(inner);
    btrcShimControlDestroy(outer);
}

int main(void) {
    assert(btrcShimInit());
    BtrcShimMenu *tree = btrcShimMenuCreate(41, true);
    assert(tree);
    assert(btrcShimMenuAdd(tree, 0, BTRC_MENU_SUBMENU, 0, "File", true, false, "", 0, "") == 1);
    assert(btrcShimMenuAdd(tree, 1, BTRC_MENU_ACTION, 90000, "Save & Keep", true, true, "S", BTRC_SHIM_MOD_CTRL, "Ctrl+S"));
    assert(btrcShimMenuAdd(tree, 1, BTRC_MENU_SEPARATOR, 0, "", false, false, "", 0, ""));
    assert(btrcShimMenuAdd(tree, 1, BTRC_MENU_ACTION, 2, "Unavailable", false, false, "", 0, ""));
    assert(btrcShimMenuPresent(tree, NULL, 0, 0));
    BtrcShimWindow *window = btrcShimWindowCreate("Menu and contacts", 320, 240);
    assert(window);
    assert(!IsWindowVisible(window->handle));
    HMENU root = GetMenu(window->handle), file = GetSubMenu(root, 0);
    assert(root && file && GetMenuItemCount(file) == 3);
    assert(GetMenuState(file, 0, MF_BYPOSITION) & MF_CHECKED);
    assert(GetMenuState(file, 1, MF_BYPOSITION) & MF_SEPARATOR);
    assert(GetMenuState(file, 2, MF_BYPOSITION) & (MF_DISABLED | MF_GRAYED));
    SendMessageW(window->handle, WM_MENUCOMMAND, 0, (LPARAM)file);
    BtrcShimEvent event;
    bool chosen = false;
    while (btrcShimPollEvent(&event)) if (event.type == BTRC_SHIM_EVENT_MENU_CHOSEN) {
        assert(event.data1 == 41 && event.data2 == 90000);
        chosen = true;
    }
    assert(chosen);
    btrcShimMenuDestroy(tree);
    assert(!GetMenu(window->handle));

    controlMovement(window);
    moveNestedView(window);
    coveredKeyboard(window->handle);
    POINTER_FLAGS down = POINTER_FLAG_DOWN | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT;
    POINTER_FLAGS move = POINTER_FLAG_UPDATE | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT;
    frame(window, 1, down, BTRC_SHIM_TOUCH_BEGAN, true);
    frame(window, 2, move, BTRC_SHIM_TOUCH_MOVED, true);
    /* Filtering the second contact must also withhold the first. */
    btrcWinQueueFilter(rejectSecond);
    frame(window, 3, move, BTRC_SHIM_TOUCH_MOVED, false);
    btrcWinQueueFilter(NULL);
    frame(window, 4, POINTER_FLAG_UP, BTRC_SHIM_TOUCH_ENDED, true);
    frame(window, 5, down, BTRC_SHIM_TOUCH_BEGAN, true);
    frame(window, 6, POINTER_FLAG_CANCELED | POINTER_FLAG_UP, BTRC_SHIM_TOUCH_CANCELLED, true);
    assert(!IsWindowVisible(window->handle));
    btrcShimWindowDestroy(window);
    puts("PASS Windows menus and two contacts");
    return 0;
}
