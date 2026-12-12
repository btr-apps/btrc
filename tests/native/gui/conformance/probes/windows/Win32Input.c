/* Input on Windows, as Windows' own UI testing gives it. The keyboard, the
 * wheel and the pointer's position are SendInput, which the system delivers
 * as it does a person's devices, to whatever window has the keyboard or is
 * under the pointer. A press and release on a native control (a child
 * window of a program's window that is neither its drawn content nor a web
 * engine's) is UI Automation: the control under the point is focused and
 * driven through its pattern (Invoke, Toggle, SelectionItem,
 * ExpandCollapse), which works whether the system or XAML draws it. A press
 * that moves before its release is a gesture, and a gesture on a control is
 * a synthetic touch (InjectSyntheticPointerInput). Everything on drawn or
 * web content is the real mouse. The probe also does a person's part of
 * bringing a window to the front, and asks it to close the way its title
 * bar does. */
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
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

static HWND titled(const char *title) {
    int length = MultiByteToWideChar(CP_UTF8, 0, title, -1, NULL, 0);
    wchar_t *wide = length > 0 ? malloc((size_t)length * sizeof *wide) : NULL;
    HWND window = NULL;
    if (wide && MultiByteToWideChar(CP_UTF8, 0, title, -1, wide, length) > 0) { window = FindWindowW(L"BtrcShimWindow", wide); }
    free(wide);
    return window && IsWindowVisible(window) ? window : NULL;
}

static bool send(INPUT *inputs, UINT count) { return SendInput(count, inputs, sizeof *inputs) == count; }

/* Absolute positions are in 65536ths of the primary screen. */
static bool sendMove(double x, double y) {
    int width = GetSystemMetrics(SM_CXSCREEN);
    int height = GetSystemMetrics(SM_CYSCREEN);
    INPUT input;
    memset(&input, 0, sizeof input);
    input.type = INPUT_MOUSE;
    input.mi.dx = (LONG)(x * 65535.0 / (double)(width > 1 ? width - 1 : 1) + 0.5);
    input.mi.dy = (LONG)(y * 65535.0 / (double)(height > 1 ? height - 1 : 1) + 0.5);
    input.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE;
    return send(&input, 1);
}

static bool sendButton(bool down) {
    INPUT input;
    memset(&input, 0, sizeof input);
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = down ? MOUSEEVENTF_LEFTDOWN : MOUSEEVENTF_LEFTUP;
    return send(&input, 1);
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

/* The pointer: where it was last sent, and a press on a control, which is
 * held until it is known to be a click or a gesture. */
static struct {
    double x, y;
    bool held;
    bool gesture;
    POINT press;
    HSYNTHETICPOINTERDEVICE touch;
} pointer;

/* Whether a screen position is on a native control of this program's
 * window: a child window that is not the drawn content (BtrcShimContent,
 * with the panel XAML shows it in) and not a web engine's. A window of the
 * caller's thread that hit-tests as transparent is passed through. */
static bool onControl(POINT at) {
    HWND under = WindowFromPoint(at);
    DWORD process = 0;
    if (under == NULL) { return false; }
    GetWindowThreadProcessId(under, &process);
    HWND root = GetAncestor(under, GA_ROOT);
    wchar_t name[64] = L"";
    if (process != GetCurrentProcessId() || root == NULL || root == under || !GetClassNameW(root, name, 64) || wcscmp(name, L"BtrcShimWindow") != 0) { return false; }
    for (HWND window = under; window != NULL && window != root; window = GetParent(window)) {
        if (!GetClassNameW(window, name, 64)) { return false; }
        if (wcscmp(name, L"BtrcShimContent") == 0 || wcsncmp(name, L"Chrome_", 7) == 0) { return false; }
    }
    return true;
}

typedef struct Press {
    POINT at;
    HRESULT result;
    /* What was done, for BTRC_CONFORMANCE_TRACE. */
    char done[160];
} Press;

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
            if (!enabled) {
                snprintf(press->done, sizeof press->done, "nothing: control type %d is disabled", (int)kind);
                result = S_OK;
            } else {
                if (focusable) { IUIAutomationElement_SetFocus(element); }
                if (invoke) { result = IUIAutomationInvokePattern_Invoke((IUIAutomationInvokePattern *)pattern); }
                if (toggle) { result = IUIAutomationTogglePattern_Toggle((IUIAutomationTogglePattern *)pattern); }
                if (select) { result = IUIAutomationSelectionItemPattern_Select((IUIAutomationSelectionItemPattern *)pattern); }
                if (expand) {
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

/* UI Automation is a client of this thread's windows, so it runs on a
 * thread of its own while this one answers it. */
static DWORD WINAPI pressing(void *context) {
    Press *press = context;
    HRESULT started = CoInitializeEx(NULL, COINIT_MULTITHREADED);
    IUIAutomation *automation = NULL;
    IUIAutomationElement *element = NULL;
    HRESULT result = CoCreateInstance(&automationClass, NULL, CLSCTX_INPROC_SERVER, &automationInterface, (void **)&automation);
    if (SUCCEEDED(result)) { result = IUIAutomation_ElementFromPoint(automation, press->at, &element); }
    if (SUCCEEDED(result) && element == NULL) { result = E_FAIL; }
    if (SUCCEEDED(result)) { result = act(automation, element, press); }
    if (element != NULL) { IUIAutomationElement_Release(element); }
    if (automation != NULL) { IUIAutomation_Release(automation); }
    if (SUCCEEDED(started)) { CoUninitialize(); }
    press->result = result;
    return 0;
}

static HRESULT automate(POINT at) {
    Press press = {at, E_FAIL, ""};
    HANDLE thread = CreateThread(NULL, 0, pressing, &press, 0, NULL);
    if (thread == NULL) { return HRESULT_FROM_WIN32(GetLastError()); }
    ULONGLONG deadline = GetTickCount64() + 10000u;
    for (;;) {
        ULONGLONG now = GetTickCount64();
        DWORD woke = MsgWaitForMultipleObjectsEx(1, &thread, now >= deadline ? 0u : (DWORD)(deadline - now), QS_ALLINPUT, MWMO_INPUTAVAILABLE);
        if (woke != WAIT_OBJECT_0 + 1) { break; }
        MSG message;
        while (PeekMessageW(&message, NULL, 0, 0, PM_REMOVE)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    bool finished = WaitForSingleObject(thread, 0) == WAIT_OBJECT_0;
    CloseHandle(thread);
    if (!finished) { return HRESULT_FROM_WIN32(ERROR_TIMEOUT); }
    if (traced()) { fprintf(stderr, "probe: automation at %ld,%ld: %s\n", at.x, at.y, press.done); }
    return press.result;
}

/* One contact of a synthetic touch screen. */
static bool touch(POINT at, POINTER_FLAGS flags) {
    if (pointer.touch == NULL) { pointer.touch = CreateSyntheticPointerDevice(PT_TOUCH, 1, POINTER_FEEDBACK_NONE); }
    if (pointer.touch == NULL) { return false; }
    POINTER_TYPE_INFO contact;
    memset(&contact, 0, sizeof contact);
    contact.type = PT_TOUCH;
    contact.touchInfo.pointerInfo.pointerType = PT_TOUCH;
    contact.touchInfo.pointerInfo.pointerId = 0;
    contact.touchInfo.pointerInfo.ptPixelLocation = at;
    contact.touchInfo.pointerInfo.pointerFlags = flags;
    contact.touchInfo.touchFlags = TOUCH_FLAG_NONE;
    contact.touchInfo.touchMask = TOUCH_MASK_CONTACTAREA | TOUCH_MASK_ORIENTATION | TOUCH_MASK_PRESSURE;
    contact.touchInfo.rcContact = (RECT){at.x - 2, at.y - 2, at.x + 2, at.y + 2};
    contact.touchInfo.orientation = 90;
    contact.touchInfo.pressure = 32000;
    return InjectSyntheticPointerInput(pointer.touch, &contact, 1);
}

static POINT pixel(double x, double y) { return (POINT){(LONG)(x + 0.5), (LONG)(y + 0.5)}; }

static bool win32Move(double x, double y) {
    POINT at = pixel(x, y);
    if (pointer.held && !pointer.gesture && (at.x != pointer.press.x || at.y != pointer.press.y)) {
        if (!touch(pointer.press, POINTER_FLAG_DOWN | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT)) { return false; }
        pointer.gesture = true;
    }
    if (pointer.gesture && !touch(at, POINTER_FLAG_UPDATE | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT)) { return false; }
    pointer.x = x;
    pointer.y = y;
    return sendMove(x, y);
}

/* A press on a control waits for what follows it; anywhere else it is the
 * mouse's. */
static bool win32Button(bool down) {
    POINT at = pixel(pointer.x, pointer.y);
    if (down) {
        pointer.held = onControl(at);
        pointer.gesture = false;
        pointer.press = at;
        return pointer.held || sendButton(true);
    }
    if (!pointer.held) { return sendButton(false); }
    pointer.held = false;
    if (pointer.gesture) {
        pointer.gesture = false;
        return touch(at, POINTER_FLAG_UP);
    }
    HRESULT result = automate(pointer.press);
    if (result != S_FALSE) { return SUCCEEDED(result); }
    /* Nothing there acts on a click: it is the mouse's after all. */
    return sendButton(true) && sendButton(false);
}

static bool win32Wheel(double deltaX, double deltaY) {
    INPUT inputs[2];
    UINT count = 0;
    memset(inputs, 0, sizeof inputs);
    if (deltaY != 0.0) {
        inputs[count].type = INPUT_MOUSE;
        inputs[count].mi.dwFlags = MOUSEEVENTF_WHEEL;
        inputs[count].mi.mouseData = (DWORD)(LONG)(deltaY * WHEEL_DELTA);
        count++;
    }
    if (deltaX != 0.0) {
        inputs[count].type = INPUT_MOUSE;
        inputs[count].mi.dwFlags = MOUSEEVENTF_HWHEEL;
        inputs[count].mi.mouseData = (DWORD)(LONG)(deltaX * WHEEL_DELTA);
        count++;
    }
    return count == 0 || send(inputs, count);
}

static void stroke(INPUT *input, WORD key, bool down) {
    memset(input, 0, sizeof *input);
    input->type = INPUT_KEYBOARD;
    input->ki.wVk = key;
    input->ki.wScan = (WORD)MapVirtualKeyW(key, MAPVK_VK_TO_VSC);
    /* The arrows share their scan codes with the number pad. */
    bool extended = key == VK_LEFT || key == VK_RIGHT || key == VK_UP || key == VK_DOWN;
    input->ki.dwFlags = (down ? 0u : KEYEVENTF_KEYUP) | (extended ? KEYEVENTF_EXTENDEDKEY : 0u);
}

static bool tap(WORD key, bool control) {
    INPUT inputs[4];
    UINT count = 0;
    if (control) { stroke(&inputs[count++], VK_CONTROL, true); }
    stroke(&inputs[count++], key, true);
    stroke(&inputs[count++], key, false);
    if (control) { stroke(&inputs[count++], VK_CONTROL, false); }
    return send(inputs, count);
}

/* Each UTF-16 unit is typed as itself: no layout has every character. */
static bool win32Text(const char *text, void (*typed)(void)) {
    int length = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, -1, NULL, 0);
    wchar_t *wide = length > 0 ? malloc((size_t)length * sizeof *wide) : NULL;
    bool sent = wide && MultiByteToWideChar(CP_UTF8, 0, text, -1, wide, length) > 0;
    for (int index = 0; sent && wide[index]; index++) {
        INPUT inputs[2];
        memset(inputs, 0, sizeof inputs);
        inputs[0].type = INPUT_KEYBOARD;
        inputs[0].ki.wScan = wide[index];
        inputs[0].ki.dwFlags = KEYEVENTF_UNICODE;
        inputs[1] = inputs[0];
        inputs[1].ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP;
        sent = send(inputs, 2);
        typed();
    }
    free(wide);
    return sent;
}

/* BTRC_CONFORMANCE_TRACE=1 says on stderr why a window could not be brought
 * to the front, for a host that cannot be watched. */
static void explain(HWND window, UINT sent) {
    const char *wanted = getenv("BTRC_CONFORMANCE_TRACE");
    if (!wanted || strcmp(wanted, "1") != 0) { return; }
    HWND front = GetForegroundWindow();
    wchar_t name[64] = L"";
    wchar_t desktop[64] = L"";
    DWORD session = 0;
    DWORD needed = 0;
    HDESK input = OpenInputDesktop(0, FALSE, GENERIC_READ);
    if (front) { GetClassNameW(front, name, 64); }
    if (input) { GetUserObjectInformationW(input, UOI_NAME, desktop, sizeof desktop, &needed); CloseDesktop(input); }
    ProcessIdToSessionId(GetCurrentProcessId(), &session);
    fprintf(stderr, "probe: wanted window %p in front, found %p (%ls); keys sent %u of 2, last error %lu; session %lu, input desktop %ls\n",
        (void *)window, (void *)front, name, sent, (unsigned long)GetLastError(), (unsigned long)session, input ? desktop : L"(none)");
}

/* A click on a window's title bar, in its left half: what a person does to a
 * window they want in front. It reaches nothing in the window's content. */
static void clickTitle(HWND window) {
    static DWORD last;
    RECT frame;
    DWORD now = GetTickCount();
    /* Two clicks in one place inside the double-click time would maximize it. */
    if (last != 0 && now - last < 2000u) { return; }
    if (!GetWindowRect(window, &frame) || frame.right - frame.left < 120) { return; }
    last = now;
    sendMove((double)(frame.left + (frame.right - frame.left) / 3), (double)(frame.top + 12));
    sendButton(true);
    sendButton(false);
}

/* The system lets a process bring its own window to the front only after
 * input reached it; a tap of Alt is the least input that counts. Where that
 * is not enough, the thread joins the input of the one that has the front,
 * which is allowed to hand it over. A shell surface that will not (the Start
 * menu, the search box, a first-run panel: a host that was just started may
 * have one open) is dismissed as a person dismisses it, with Escape and then
 * a click on the window wanted. */
static bool toFront(HWND window) {
    if (GetForegroundWindow() == window) { return true; }
    INPUT inputs[2];
    stroke(&inputs[0], VK_MENU, true);
    stroke(&inputs[1], VK_MENU, false);
    UINT sent = SendInput(2, inputs, sizeof *inputs);
    if (IsIconic(window)) { ShowWindow(window, SW_RESTORE); }
    for (int attempt = 0; attempt < 2; attempt++) {
        HWND front = GetForegroundWindow();
        DWORD other = front ? GetWindowThreadProcessId(front, NULL) : 0;
        DWORD self = GetCurrentThreadId();
        bool joined = other != 0 && other != self && AttachThreadInput(self, other, TRUE);
        BringWindowToTop(window);
        SetForegroundWindow(window);
        if (joined) { AttachThreadInput(self, other, FALSE); }
        if (GetForegroundWindow() == window) { return true; }
        if (attempt == 0) {
            tap(VK_ESCAPE, false);
            Sleep(120);
        }
    }
    clickTitle(window);
    Sleep(120);
    if (GetForegroundWindow() == window) { return true; }
    explain(window, sent);
    return false;
}

static bool win32Activate(const char *title) {
    HWND window = titled(title);
    return window && toFront(window);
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

/* BTRC_CONFORMANCE_TRACE=1: what a press to a modal is about to meet. */
static void describe(const char *what, HWND window) {
    wchar_t name[64] = L"";
    wchar_t title[64] = L"";
    DWORD process = 0;
    if (window) {
        GetClassNameW(window, name, 64);
        GetWindowTextW(window, title, 64);
        GetWindowThreadProcessId(window, &process);
    }
    fprintf(stderr, " %s %p [%ls] '%ls'%s%s%s;", what, (void *)window, name, title,
        window && process == GetCurrentProcessId() ? " ours" : "",
        window && !IsWindowVisible(window) ? " hidden" : "", window && !IsWindowEnabled(window) ? " disabled" : "");
}

static bool win32Key(int key) {
    if (traced() && (key == CONFORMANCE_KEY_RETURN || key == CONFORMANCE_KEY_ESCAPE || key == CONFORMANCE_KEY_SELECT_ALL)) {
        GUITHREADINFO thread = { .cbSize = sizeof thread };
        if (GetGUIThreadInfo(0, &thread)) {
            DWORD process = 0;
            wchar_t focusClass[64] = L"";
            if (thread.hwndFocus) {
                GetWindowThreadProcessId(thread.hwndFocus, &process);
                GetClassNameW(thread.hwndFocus, focusClass, 64);
            }
            fprintf(stderr, "probe: key %d;", key);
            describe("foreground", thread.hwndActive);
            fprintf(stderr, " focus %p [%ls] process %lu", (void *)thread.hwndFocus, focusClass, (unsigned long)process);
            if (process == GetCurrentProcessId() && _wcsicmp(focusClass, L"Edit") == 0) {
                fprintf(stderr, " length %d", GetWindowTextLengthW(thread.hwndFocus));
            }
            fputc('\n', stderr);
        }
    }
    switch (key) {
    case CONFORMANCE_KEY_RETURN: return tap(VK_RETURN, false);
    case CONFORMANCE_KEY_ESCAPE: return tap(VK_ESCAPE, false);
    case CONFORMANCE_KEY_TAB: return tap(VK_TAB, false);
    case CONFORMANCE_KEY_LEFT: return tap(VK_LEFT, false);
    case CONFORMANCE_KEY_RIGHT: return tap(VK_RIGHT, false);
    case CONFORMANCE_KEY_UP: return tap(VK_UP, false);
    case CONFORMANCE_KEY_DOWN: return tap(VK_DOWN, false);
    case CONFORMANCE_KEY_BACKSPACE: return tap(VK_BACK, false);
    case CONFORMANCE_KEY_SELECT_ALL: return tap('A', true);
    default: return false;
    }
}

/* A modal a program opens while it is not the foreground program does not
 * get the keyboard: bring it to the front as a person's click would. */
static bool win32Front(void) {
    HWND modal = NULL;
    EnumWindows(owning, (LPARAM)&modal);
    if (traced()) {
        HWND front = GetForegroundWindow();
        GUITHREADINFO threads = { .cbSize = sizeof threads };
        fprintf(stderr, "probe:");
        describe("modal", modal);
        describe("foreground", front);
        if (front && GetGUIThreadInfo(GetWindowThreadProcessId(front, NULL), &threads)) {
            describe("focus", threads.hwndFocus);
            fprintf(stderr, "%s", threads.flags & (GUI_INMENUMODE | GUI_SYSTEMMENUMODE | GUI_POPUPMENUMODE) ? " in a menu;" : "");
        }
        fprintf(stderr, "\n");
    }
    return modal && toFront(modal);
}

/* The top-level window at a screen position, when another program's. */
static bool win32Covered(double x, double y, char *name, int size) {
    POINT point = { (LONG)x, (LONG)y };
    HWND under = WindowFromPoint(point);
    HWND top = under ? GetAncestor(under, GA_ROOT) : NULL;
    DWORD process = 0;
    if (!top) { return false; }
    GetWindowThreadProcessId(top, &process);
    if (process == GetCurrentProcessId()) { return false; }
    wchar_t kind[64] = L"";
    wchar_t title[64] = L"";
    GetClassNameW(top, kind, 64);
    GetWindowTextW(top, title, 64);
    snprintf(name, (size_t)size, "[%ls] '%ls' process %lu", kind, title, (unsigned long)process);
    return true;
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
    .fillsScreen = win32FillsScreen, .front = win32Front, .covered = win32Covered,
};

/* Input needs a desktop to arrive on: a session without one has none. */
const RealInput *realInputWin32(void) { return GetDesktopWindow() && GetSystemMetrics(SM_CXSCREEN) > 0 ? &win32Input : NULL; }
