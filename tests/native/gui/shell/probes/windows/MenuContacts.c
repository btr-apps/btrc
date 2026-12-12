/* Call the linked-in Win32 toolkit directly. */
#include "../../../../../../src/stdlib/UI/Native/Shim/ShimBuiltinNames.h"
#include "Windows/Win32ShimPrivate.h"
#include "Shim/Menu.h"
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
