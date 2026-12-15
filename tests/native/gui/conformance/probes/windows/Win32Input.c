/* The probe addresses a conformance window directly. Clicks on native
 * controls use UI Automation. Pointer gestures, wheel and keyboard input
 * are messages to the window or its children. */
#include "../shim/RealInput.h"
#include "../ConformanceProbe.h"

#ifndef UNICODE
#define UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
#include <ole2.h>
#include <uiautomation.h>
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

/* ModalProbe selects a dialog on a helper thread. It must never change
 * which window the main thread addresses. */
static _Thread_local HWND selected;
/* Last control clicked in this thread's selected window. A covered window
 * can retain focus on the frame even after UI Automation accepts a click. */
static _Thread_local HWND focusFallback;

static DWORD processOf(HWND window) {
    DWORD process = 0;
    if (window != NULL) { GetWindowThreadProcessId(window, &process); }
    return process;
}

static bool belongs(HWND root, HWND window) {
    return processOf(root) == GetCurrentProcessId() && processOf(window) == GetCurrentProcessId() && GetAncestor(window, GA_ROOT) == root;
}

static bool hasClass(HWND window, const wchar_t *wanted) {
    wchar_t name[96];
    return window != NULL && GetClassNameW(window, name, 96) != 0 && wcscmp(name, wanted) == 0;
}

static bool pointInWindow(HWND window, POINT screenAt) {
    RECT bounds;
    if (!window || !IsWindowVisible(window) || !GetWindowRect(window, &bounds) || !PtInRect(&bounds, screenAt)) { return false; }
    HRGN region = CreateRectRgn(0, 0, 0, 0);
    if (region == NULL) { return true; }
    int kind = GetWindowRgn(window, region);
    bool inside = true;
    if (kind == NULLREGION) {
        inside = false;
    } else if (kind != ERROR) {
        inside = PtInRegion(region, screenAt.x - bounds.left, screenAt.y - bounds.top) != 0;
    }
    DeleteObject(region);
    return inside;
}

static HWND titled(const char *title) {
    int length = MultiByteToWideChar(CP_UTF8, 0, title, -1, NULL, 0);
    wchar_t *wide = length > 0 ? malloc((size_t)length * sizeof *wide) : NULL;
    HWND window = NULL;
    if (wide && MultiByteToWideChar(CP_UTF8, 0, title, -1, wide, length) > 0) {
        while ((window = FindWindowExW(NULL, window, L"BtrcShimWindow", wide)) != NULL) {
            if (belongs(window, window) && IsWindowVisible(window)) { break; }
        }
    }
    free(wide);
    return window;
}

static bool traced(void);

/* UI Automation's identifiers (UIAutomationClient.idl), named here so the
 * probe links no table of them. */
static const CLSID automationClass = {0xff48dba4, 0x60ef, 0x4201, {0xaa, 0x87, 0x54, 0x10, 0x3e, 0xef, 0x59, 0x4e}};
static const IID automationInterface = {0x30cbe57d, 0xd9d0, 0x452a, {0xab, 0x13, 0x7a, 0xc5, 0xac, 0x48, 0x25, 0xee}};
static const IID invokeInterface = {0xfb377fbe, 0x8ea6, 0x46d5, {0x9c, 0x73, 0x64, 0x99, 0x64, 0x2d, 0x30, 0x59}};
static const IID toggleInterface = {0x94cf8058, 0x9b8d, 0x4ab9, {0x8b, 0xfd, 0x4c, 0xd0, 0xa3, 0x3c, 0x8c, 0x70}};
static const IID selectionItemInterface = {0xa8efa66a, 0x0fda, 0x421a, {0x91, 0x94, 0x38, 0x02, 0x1f, 0x35, 0x78, 0xea}};
static const IID expandCollapseInterface = {0x619be086, 0x1f4e, 0x4ee4, {0xba, 0xfa, 0x21, 0x01, 0x28, 0x73, 0x87, 0x30}};

typedef struct Press {
    LONG references;
    LONG cancelled;
    HWND root;
    HWND target;
    HWND focused;
    POINT at;
    HRESULT result;
    /* What was done, for BTRC_CONFORMANCE_TRACE. */
    char done[160];
} Press;

static void releasePress(Press *press) {
    if (InterlockedDecrement(&press->references) == 0) { free(press); }
}

static bool canPress(Press *press) {
    return !InterlockedCompareExchange(&press->cancelled, 0, 0) && belongs(press->root, press->target) &&
        pointInWindow(press->root, press->at) && pointInWindow(press->target, press->at);
}

/* XAML elements often have no HWND. Check the process on the path to
 * their nearest native ancestor, then check the ancestor's window. */
static bool localElement(IUIAutomation *automation, IUIAutomationElement *element, Press *press) {
    IUIAutomationTreeWalker *walker = NULL;
    bool local = false;
    IUIAutomationElement_AddRef(element);
    for (int depth = 0; element && depth < 32; depth++) {
        int process = 0;
        UIA_HWND window = NULL;
        if (FAILED(IUIAutomationElement_get_CurrentProcessId(element, &process)) || (DWORD)process != GetCurrentProcessId() ||
            FAILED(IUIAutomationElement_get_CurrentNativeWindowHandle(element, &window))) { break; }
        if (window != NULL) { local = belongs(press->root, (HWND)window); break; }
        if (!walker && FAILED(IUIAutomation_get_RawViewWalker(automation, &walker))) { break; }
        IUIAutomationElement *parent = NULL;
        if (!walker || FAILED(IUIAutomationTreeWalker_GetParentElement(walker, element, &parent))) { break; }
        IUIAutomationElement_Release(element);
        element = parent;
    }
    if (element) { IUIAutomationElement_Release(element); }
    if (walker) { IUIAutomationTreeWalker_Release(walker); }
    return local;
}

static bool supports(IUIAutomationElement *element, PATTERNID pattern, const IID *type, IUnknown **found) {
    *found = NULL;
    return SUCCEEDED(IUIAutomationElement_GetCurrentPatternAs(element, pattern, type, (void **)found)) && *found != NULL;
}

static bool has(IUIAutomationElement *element, PATTERNID pattern) {
    IUnknown *found = NULL;
    if (FAILED(IUIAutomationElement_GetCurrentPattern(element, pattern, &found)) || found == NULL) { return false; }
    IUnknown_Release(found);
    return true;
}

/* A control's own action, as a click gives it. The element under a point
 * may be a part of the control (a button's text): the nearest ancestor with
 * an action is the control. S_FALSE when nothing up to the window has one. */
static HRESULT act(IUIAutomation *automation, IUIAutomationElement *element, Press *press) {
    IUIAutomationTreeWalker *walker = NULL;
    HRESULT result = IUIAutomation_get_ControlViewWalker(automation, &walker);
    IUIAutomationElement_AddRef(element);
    for (int depth = 0; SUCCEEDED(result) && element != NULL && depth < 12; depth++) {
        if (!localElement(automation, element, press) || !canPress(press)) { result = E_ACCESSDENIED; break; }
        CONTROLTYPEID kind = 0;
        BOOL enabled = TRUE;
        BOOL focusable = FALSE;
        IUnknown *pattern = NULL;
        IUIAutomationElement_get_CurrentControlType(element, &kind);
        if (kind == UIA_WindowControlTypeId) { break; }
        IUIAutomationElement_get_CurrentIsEnabled(element, &enabled);
        IUIAutomationElement_get_CurrentIsKeyboardFocusable(element, &focusable);
        bool invoke = supports(element, UIA_InvokePatternId, &invokeInterface, &pattern);
        bool toggle = !invoke && supports(element, UIA_TogglePatternId, &toggleInterface, &pattern);
        bool select = !invoke && !toggle && supports(element, UIA_SelectionItemPatternId, &selectionItemInterface, &pattern);
        bool expand = !invoke && !toggle && !select && supports(element, UIA_ExpandCollapsePatternId, &expandCollapseInterface, &pattern);
        bool editable = !invoke && !toggle && !select && !expand && focusable && (has(element, UIA_ValuePatternId) || has(element, UIA_TextPatternId));
        if (invoke || toggle || select || expand || editable) {
            /* A click on a disabled control does nothing. */
            if (!canPress(press)) {
                result = E_ACCESSDENIED;
            } else if (!enabled) {
                snprintf(press->done, sizeof press->done, "nothing: control type %d is disabled", (int)kind);
                result = S_OK;
            } else {
                if (focusable) {
                    UIA_HWND native = NULL;
                    if (SUCCEEDED(IUIAutomationElement_get_CurrentNativeWindowHandle(element, &native)) && native != NULL) {
                        press->focused = (HWND)native;
                    } else {
                        press->focused = press->target;
                    }
                    result = IUIAutomationElement_SetFocus(element);
                }
                if (!canPress(press)) { result = E_ACCESSDENIED; }
                else if (invoke) { result = IUIAutomationInvokePattern_Invoke((IUIAutomationInvokePattern *)pattern); }
                else if (toggle) { result = IUIAutomationTogglePattern_Toggle((IUIAutomationTogglePattern *)pattern); }
                else if (select) { result = IUIAutomationSelectionItemPattern_Select((IUIAutomationSelectionItemPattern *)pattern); }
                else if (expand) {
                    enum ExpandCollapseState state = ExpandCollapseState_Collapsed;
                    IUIAutomationExpandCollapsePattern_get_CurrentExpandCollapseState((IUIAutomationExpandCollapsePattern *)pattern, &state);
                    result = state == ExpandCollapseState_Expanded ? IUIAutomationExpandCollapsePattern_Collapse((IUIAutomationExpandCollapsePattern *)pattern) : IUIAutomationExpandCollapsePattern_Expand((IUIAutomationExpandCollapsePattern *)pattern);
                }
                snprintf(press->done, sizeof press->done, "%s control type %d at depth %d: 0x%08lx", invoke ? "invoked" : toggle ? "toggled" : select ? "selected" : expand ? "expanded or collapsed" : "focused",
                    (int)kind, depth, (unsigned long)result);
            }
            if (pattern != NULL) { IUnknown_Release(pattern); }
            IUIAutomationElement_Release(element);
            IUIAutomationTreeWalker_Release(walker);
            return result;
        }
        IUIAutomationElement *parent = NULL;
        result = IUIAutomationTreeWalker_GetParentElement(walker, element, &parent);
        IUIAutomationElement_Release(element);
        element = parent;
    }
    if (element != NULL) { IUIAutomationElement_Release(element); }
    if (walker != NULL) { IUIAutomationTreeWalker_Release(walker); }
    snprintf(press->done, sizeof press->done, "no control with an action");
    return FAILED(result) ? result : S_FALSE;
}

static IUIAutomationElement *elementAtInSubtree(IUIAutomation *automation, IUIAutomationElement *root, POINT at) {
    IUIAutomationTreeWalker *walker = NULL;
    if (FAILED(IUIAutomation_get_ControlViewWalker(automation, &walker)) || walker == NULL) {
        IUIAutomationElement_AddRef(root);
        return root;
    }
    IUIAutomationElement *current = root;
    IUIAutomationElement_AddRef(current);
    for (int depth = 0; depth < 6; depth++) {
        IUIAutomationElement *child = NULL;
        if (FAILED(IUIAutomationTreeWalker_GetFirstChildElement(walker, current, &child)) || child == NULL) { break; }
        IUIAutomationElement *match = NULL;
        while (child != NULL) {
            RECT bounds = {0, 0, 0, 0};
            if (SUCCEEDED(IUIAutomationElement_get_CurrentBoundingRectangle(child, &bounds)) &&
                at.x >= bounds.left && at.x < bounds.right && at.y >= bounds.top && at.y < bounds.bottom) {
                match = child;
                break;
            }
            IUIAutomationElement *next = NULL;
            HRESULT hr = IUIAutomationTreeWalker_GetNextSiblingElement(walker, child, &next);
            IUIAutomationElement_Release(child);
            if (FAILED(hr)) { child = NULL; break; }
            child = next;
        }
        if (match == NULL) { break; }
        IUIAutomationElement_Release(current);
        current = match;
    }
    IUIAutomationTreeWalker_Release(walker);
    return current;
}

/* UI Automation is a client of this thread's windows, so it runs on a
 * thread of its own while this one answers it. */
static DWORD WINAPI pressing(void *context) {
    Press *press = context;
    HRESULT started = CoInitializeEx(NULL, COINIT_MULTITHREADED);
    IUIAutomation *automation = NULL;
    IUIAutomationElement *element = NULL;
    HRESULT result = FAILED(started) ? started : CoCreateInstance(&automationClass, NULL, CLSCTX_INPROC_SERVER, &automationInterface, (void **)&automation);
    if (SUCCEEDED(result) && !canPress(press)) { result = E_ACCESSDENIED; }
    if (SUCCEEDED(result)) {
        if (WindowFromPoint(press->at) == press->target) {
            result = IUIAutomation_ElementFromPoint(automation, press->at, &element);
        }
        if (FAILED(result) || element == NULL || !localElement(automation, element, press)) {
            if (element != NULL) { IUIAutomationElement_Release(element); element = NULL; }
            IUIAutomationElement *fromHandle = NULL;
            result = IUIAutomation_ElementFromHandle(automation, press->target, &fromHandle);
            if (SUCCEEDED(result) && fromHandle != NULL) {
                element = elementAtInSubtree(automation, fromHandle, press->at);
                IUIAutomationElement_Release(fromHandle);
            }
        }
    }
    if (SUCCEEDED(result) && element == NULL) { result = E_FAIL; }
    if (SUCCEEDED(result)) { result = act(automation, element, press); }
    if (element != NULL) { IUIAutomationElement_Release(element); }
    if (automation != NULL) { IUIAutomation_Release(automation); }
    if (SUCCEEDED(started)) { CoUninitialize(); }
    press->result = result;
    releasePress(press);
    return 0;
}

static HRESULT automate(HWND target, POINT at, HWND *focusedOut) {
    /* A timed-out COM call may outlive the message pump's deadline. */
    Press *press = calloc(1, sizeof *press);
    if (!press) { return E_OUTOFMEMORY; }
    press->references = 2;
    press->root = selected;
    press->target = target;
    press->at = at;
    HANDLE thread = CreateThread(NULL, 0, pressing, press, 0, NULL);
    if (thread == NULL) {
        HRESULT error = HRESULT_FROM_WIN32(GetLastError());
        free(press);
        return error;
    }
    ULONGLONG deadline = GetTickCount64() + 10000u;
    for (;;) {
        ULONGLONG now = GetTickCount64();
        if (now >= deadline) { break; }
        DWORD woke = MsgWaitForMultipleObjectsEx(1, &thread, (DWORD)(deadline - now), QS_ALLINPUT, MWMO_INPUTAVAILABLE);
        if (woke != WAIT_OBJECT_0 + 1) { break; }
        MSG message;
        if (PeekMessageW(&message, NULL, 0, 0, PM_REMOVE)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    bool finished = WaitForSingleObject(thread, 0) == WAIT_OBJECT_0;
    CloseHandle(thread);
    if (!finished) { InterlockedExchange(&press->cancelled, 1); }
    if (finished && traced()) {
        fprintf(stderr, "probe: automation at %ld,%ld: %s\n", at.x, at.y, press->done);
        fflush(stderr);
    }
    if (focusedOut != NULL) { *focusedOut = finished ? press->focused : NULL; }
    HRESULT result = finished ? press->result : HRESULT_FROM_WIN32(ERROR_TIMEOUT);
    releasePress(press);
    return result;
}

/* A press stays on its original target throughout a drag. A control click
 * waits for release so UI Automation and the mouse never both activate it. */
static struct {
    HWND held;
    bool pending;
    POINT at;
    POINT press;
} pointer;

/* Only the selected window's own WebView2 may cross a process boundary.
 * Its host records the browser PID obtained from the control's COM object. */
static bool webTarget(HWND target) {
    DWORD process = processOf(target);
    if (!process || GetAncestor(target, GA_ROOT) != selected) { return false; }
    for (HWND at = target; at != NULL && at != selected; at = GetAncestor(at, GA_PARENT)) {
        if (hasClass(at, L"BtrcShimWebHost") && belongs(selected, at)) {
            return process == GetCurrentProcessId() || process == (DWORD)(UINT_PTR)GetPropW(at, L"BtrcWebBrowserProcess");
        }
        DWORD owner = processOf(at);
        if (owner != process && owner != GetCurrentProcessId()) { return false; }
    }
    return false;
}

/* Walk the selected window's own child hierarchy in Z-order when another
 * desktop window covers it so WindowFromPoint would name a foreign window. */
static HWND childAt(HWND parent, POINT screenAt, int depth) {
    if (depth > 32 || !pointInWindow(parent, screenAt)) { return NULL; }
    for (HWND child = GetWindow(parent, GW_CHILD); child != NULL; child = GetWindow(child, GW_HWNDNEXT)) {
        if (!pointInWindow(child, screenAt)) { continue; }
        if ((GetWindowLongPtrW(child, GWL_EXSTYLE) & WS_EX_TRANSPARENT) != 0) { continue; }
        if (processOf(child) == GetCurrentProcessId()) {
            if (SendMessageW(child, WM_NCHITTEST, 0, MAKELPARAM(screenAt.x, screenAt.y)) == HTTRANSPARENT) { continue; }
            HWND deeper = childAt(child, screenAt, depth + 1);
            return deeper != NULL ? deeper : child;
        }
        if (webTarget(child)) {
            HWND deeper = childAt(child, screenAt, depth + 1);
            return deeper != NULL ? deeper : child;
        }
    }
    return parent;
}

static HWND resolveHit(HWND hit) {
    if (!hit) { return NULL; }
    if (!belongs(selected, hit)) { return webTarget(hit) ? hit : NULL; }
    for (HWND parent = hit; parent != NULL && parent != selected; parent = GetAncestor(parent, GA_PARENT)) {
        if (hasClass(parent, L"BtrcShimContent")) { return selected; }
    }
    return hit;
}

static HWND targetAt(POINT at) {
    if (!belongs(selected, selected)) { return NULL; }
    HWND hit = resolveHit(WindowFromPoint(at));
    if (hit != NULL) { return hit; }
    return resolveHit(childAt(selected, at, 0));
}

static bool mouse(HWND target, UINT message, POINT at, WPARAM flags) {
    if (!target || !ScreenToClient(target, &at)) { return false; }
    if (!belongs(selected, target) && !webTarget(target)) { return false; }
    return PostMessageW(target, message, flags, MAKELPARAM(at.x, at.y)) != 0;
}

static bool win32Move(double x, double y) {
    if (!(x >= LONG_MIN && x <= LONG_MAX && y >= LONG_MIN && y <= LONG_MAX)) { return false; }
    POINT at = {(LONG)lround(x), (LONG)lround(y)};
    HWND target = pointer.held ? pointer.held : targetAt(at);
    if (!target) { return false; }
    if (pointer.pending) {
        if (at.x == pointer.press.x && at.y == pointer.press.y) { return true; }
        if (!mouse(target, WM_LBUTTONDOWN, pointer.press, MK_LBUTTON)) { return false; }
        focusFallback = target != selected && !hasClass(target, L"BtrcShimHost") ? target : NULL;
        pointer.pending = false;
    }
    pointer.at = at;
    return mouse(target, WM_MOUSEMOVE, at, pointer.held ? MK_LBUTTON : 0);
}

static bool win32MoveInWindow(double x, double y) {
    POINT origin = {0, 0};
    if (!belongs(selected, selected) || !ClientToScreen(selected, &origin)) { return false; }
    double scale = (double)GetDpiForWindow(selected) / 96.0;
    return scale > 0.0 && win32Move(origin.x + x * scale, origin.y + y * scale);
}

/* An Edit or ComboBox receives its own keys. UI Automation can identify
 * the enclosing window instead, or expand a list without setting focus. */
static HWND clickedControl(HWND hit, HWND focused) {
    if (hasClass(hit, L"Edit") || hasClass(hit, L"ComboBox")) { return hit; }
    return focused;
}

static bool win32Button(bool down) {
    if (down) {
        HWND target = targetAt(pointer.at);
        if (!target || pointer.held) { return false; }
        /* BtrcShimHost is a noninteractive view container; mouse messages posted
         * to it flow directly into btrcWinObserve without a cross-thread UIA probe. */
        pointer.pending = target != selected && !webTarget(target) && !hasClass(target, L"BtrcShimHost");
        if (!pointer.pending) {
            if (!mouse(target, WM_LBUTTONDOWN, pointer.at, MK_LBUTTON)) { return false; }
            focusFallback = target != selected && !hasClass(target, L"BtrcShimHost") ? target : NULL;
        }
        pointer.held = target;
        pointer.press = pointer.at;
        return true;
    }
    HWND target = pointer.held;
    pointer.held = NULL;
    if (!target) { return false; }
    if (pointer.pending) {
        pointer.pending = false;
        HWND focused = NULL;
        HRESULT result = automate(target, pointer.press, &focused);
        if (result != S_FALSE) {
            if (SUCCEEDED(result)) { focusFallback = clickedControl(target, focused); }
            return SUCCEEDED(result);
        }
        /* A noninteractive XAML panel leaves pointer events to its host. */
        for (HWND parent = target; parent != NULL && parent != selected; parent = GetAncestor(parent, GA_PARENT)) {
            if (hasClass(parent, L"BtrcXamlHost")) { target = parent; break; }
        }
        if (!mouse(target, WM_LBUTTONDOWN, pointer.press, MK_LBUTTON)) { return false; }
        focusFallback = target != selected && !hasClass(target, L"BtrcShimHost") ? target : NULL;
    }
    return mouse(target, WM_LBUTTONUP, pointer.at, 0);
}

/* The shim routes wheel events to the view under the indicated screen point. */
static bool win32Wheel(double deltaX, double deltaY) {
    LPARAM point = MAKELPARAM(pointer.at.x, pointer.at.y);
    if (!belongs(selected, selected) || !targetAt(pointer.at)) { return false; }
    if (deltaY && !PostMessageW(selected, WM_MOUSEWHEEL, MAKEWPARAM(0, (SHORT)(deltaY * WHEEL_DELTA)), point)) { return false; }
    return !deltaX || PostMessageW(selected, WM_MOUSEHWHEEL, MAKEWPARAM(0, (SHORT)(deltaX * WHEEL_DELTA)), point);
}

/* A select's focused popup can be an owned top-level window. It must
 * belong to the same UI thread and be owned directly by our window tree. */
static bool localFocus(HWND target) {
    if (belongs(selected, target)) { return true; }
    HWND popup = target ? GetAncestor(target, GA_ROOT) : NULL;
    if (!popup || !belongs(popup, target)) { return false; }
    DWORD thread = GetWindowThreadProcessId(selected, NULL);
    if (!thread || GetWindowThreadProcessId(popup, NULL) != thread || GetWindowThreadProcessId(target, NULL) != thread) { return false; }
    if (belongs(selected, GetWindow(popup, GW_OWNER))) { return true; }
    if (hasClass(popup, L"ComboLBox") && focusFallback != NULL && belongs(selected, focusFallback) && hasClass(focusFallback, L"ComboBox")) {
        COMBOBOXINFO combo = {.cbSize = sizeof combo};
        if (GetComboBoxInfo(focusFallback, &combo) && combo.hwndList == popup) { return true; }
    }
    return false;
}

typedef struct OwnedSearch {
    HWND owner;
    HWND found;
} OwnedSearch;

static BOOL CALLBACK ownedFrameCallback(HWND window, LPARAM data) {
    OwnedSearch *search = (OwnedSearch *)data;
    if (window == search->owner || !IsWindowVisible(window) || !IsWindowEnabled(window)) { return TRUE; }
    if (GetWindow(window, GW_OWNER) == search->owner && hasClass(window, L"BtrcShimFrame")) {
        search->found = window;
        return FALSE;
    }
    return TRUE;
}

static HWND keyboardRecipient(DWORD thread, HWND focus) {
    if (focus && !localFocus(focus)) { return NULL; }
    if (focus && focus != selected && !hasClass(focus, L"BtrcShimContent")) {
        HWND root = GetAncestor(focus, GA_ROOT);
        return root && IsWindowEnabled(root) && IsWindowVisible(root) ? focus : NULL;
    }
    OwnedSearch popup = {selected, NULL};
    EnumThreadWindows(thread, ownedFrameCallback, (LPARAM)&popup);
    if (popup.found != NULL) { return popup.found; }
    if (focusFallback != NULL && IsWindow(focusFallback) && localFocus(focusFallback) &&
        IsWindowVisible(focusFallback) && IsWindowEnabled(focusFallback)) {
        HWND root = GetAncestor(focusFallback, GA_ROOT);
        if (root && IsWindowEnabled(root) && IsWindowVisible(root)) { return focusFallback; }
    }
    return IsWindowEnabled(selected) ? selected : NULL;
}

static HWND keyboardTarget(void) {
    if (!belongs(selected, selected) || !IsWindowVisible(selected)) { return NULL; }
    DWORD thread = GetWindowThreadProcessId(selected, NULL);
    GUITHREADINFO info = {.cbSize = sizeof info};
    if (!thread || !GetGUIThreadInfo(thread, &info)) { return NULL; }
    HWND target = keyboardRecipient(thread, info.hwndFocus);
    if (traced()) {
        wchar_t focused[96] = L"-", clicked[96] = L"-", recipient[96] = L"-";
        if (info.hwndFocus) { GetClassNameW(info.hwndFocus, focused, 96); }
        if (focusFallback) { GetClassNameW(focusFallback, clicked, 96); }
        if (target) { GetClassNameW(target, recipient, 96); }
        fprintf(stderr, "probe: keyboard focus=%ls clicked=%ls target=%ls\n", focused, clicked, recipient);
    }
    return target;
}

static bool tap(WORD key) {
    HWND target = keyboardTarget();
    if (!target) { return false; }
    DWORD scan = MapVirtualKeyW(key, MAPVK_VK_TO_VSC);
    DWORD flags = (scan << 16) | 1u;
    if (key == VK_LEFT || key == VK_RIGHT || key == VK_UP || key == VK_DOWN) { flags |= 1u << 24; }
    return PostMessageW(target, WM_KEYDOWN, key, flags) && localFocus(target) &&
        PostMessageW(target, WM_KEYUP, key, flags | 0xc0000000u);
}

static bool win32Text(const char *text, void (*typed)(void)) {
    int length = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, NULL, 0);
    wchar_t *wide = length > 0 ? malloc((size_t)length * sizeof *wide) : NULL;
    bool sent = wide && MultiByteToWideChar(CP_UTF8, 0, text, -1, wide, length) > 0;
    HWND target = keyboardTarget();
    for (int index = 0; sent && wide[index]; index++) {
        sent = localFocus(target) && PostMessageW(target, WM_CHAR, wide[index], 1);
        if (sent) { typed(); }
    }
    free(wide);
    return sent;
}

static bool win32Activate(const char *title) {
    HWND found = titled(title);
    if (found != selected) { focusFallback = NULL; }
    selected = found;
    return selected != NULL;
}

/* The modal the program has open: its topmost window, other than the
 * program's own, that takes input, has a title bar, and is either owned or a
 * standard system dialog (#32770, which an STA worker-thread file/folder
 * picker shows unowned to avoid cross-thread owner deadlocks). The window an
 * owner names as its enabled popup will not do: a tooltip the modal shows
 * while the pointer rests on one of its buttons is one too, and a key sent
 * to a tooltip dismisses nothing. */
static BOOL CALLBACK owning(HWND window, LPARAM found) {
    DWORD process = 0;
    wchar_t name[32] = L"";
    GetWindowThreadProcessId(window, &process);
    if (process != GetCurrentProcessId() || !IsWindowVisible(window) || !IsWindowEnabled(window)) { return TRUE; }
    if (!GetClassNameW(window, name, 32) || wcscmp(name, L"BtrcShimWindow") == 0) { return TRUE; }
    if ((GetWindowLongPtrW(window, GWL_STYLE) & WS_CAPTION) != WS_CAPTION) { return TRUE; }
    if (GetWindow(window, GW_OWNER) == NULL && wcscmp(name, L"#32770") != 0) { return TRUE; }
    *(HWND *)found = window;
    return FALSE;
}

static bool traced(void) {
    const char *wanted = getenv("BTRC_CONFORMANCE_TRACE");
    return wanted && strcmp(wanted, "1") == 0;
}

static bool win32Key(int key) {
    switch (key) {
    case CONFORMANCE_KEY_RETURN: return tap(VK_RETURN);
    case CONFORMANCE_KEY_ESCAPE: return tap(VK_ESCAPE);
    case CONFORMANCE_KEY_TAB: return tap(VK_TAB);
    case CONFORMANCE_KEY_LEFT: return tap(VK_LEFT);
    case CONFORMANCE_KEY_RIGHT: return tap(VK_RIGHT);
    case CONFORMANCE_KEY_UP: return tap(VK_UP);
    case CONFORMANCE_KEY_DOWN: return tap(VK_DOWN);
    case CONFORMANCE_KEY_BACKSPACE: return tap(VK_BACK);
    case CONFORMANCE_KEY_SELECT_ALL: {
        HWND target = keyboardTarget();
        if (!target) { return false; }
        if (hasClass(target, L"Edit")) { return PostMessageW(target, EM_SETSEL, 0, -1); }
        /* Ctrl+A's translated character, with no change to the keyboard state. */
        return PostMessageW(target, WM_CHAR, 1, 1);
    }
    default: return false;
    }
}

static bool win32Front(void) {
    HWND modal = NULL;
    EnumWindows(owning, (LPARAM)&modal);
    if (modal != selected) { focusFallback = NULL; }
    selected = modal;
    return selected != NULL;
}

static bool win32Close(const char *title) {
    HWND window = titled(title);
    return window && PostMessageW(window, WM_CLOSE, 0, 0);
}

static bool win32Origin(const char *title, double *x, double *y) {
    HWND window = titled(title);
    POINT origin = {0, 0};
    if (!window || !ClientToScreen(window, &origin)) { return false; }
    *x = origin.x;
    *y = origin.y;
    return true;
}

static void win32Extent(double *width, double *height) {
    *width = GetSystemMetrics(SM_CXSCREEN);
    *height = GetSystemMetrics(SM_CYSCREEN);
}

/* A window has the size it asks for. */
static bool win32FillsScreen(void) { return false; }

static const RealInput win32Input = {
    .move = win32Move, .button = win32Button, .wheel = win32Wheel, .key = win32Key, .text = win32Text,
    .activate = win32Activate, .close = win32Close, .origin = win32Origin, .extent = win32Extent,
    .fillsScreen = win32FillsScreen, .front = win32Front, .moveInWindow = win32MoveInWindow,
};

/* Input needs a desktop to arrive on: a session without one has none. */
const RealInput *realInputWin32(void) { return GetDesktopWindow() && GetSystemMetrics(SM_CXSCREEN) > 0 ? &win32Input : NULL; }
