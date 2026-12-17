#include "../Shim/ShimBuiltinNames.h"
#include "Win32ShimPrivate.h"
#include <hidsdi.h>
#include <hidpi.h>
#include <stddef.h>
#include <stdint.h>
struct WinPadReport;
struct WinPadAxis;
struct WinPointerFrame;
static void *winPadLinks(HANDLE device, struct BtrcWinPad *pad, unsigned int *count);
static bool winFingerLink(const void *links, unsigned int index);
static bool winPadAxis(void *descriptor, unsigned short link, bool horizontal, struct WinPadAxis *axis);
static bool winUsage(const struct WinPadReport *report, int page, unsigned short link, int usage, unsigned int *value);
static bool winUsages(const struct WinPadReport *report, unsigned short link, unsigned int *count);
static void winReadPointer(struct WinPointerFrame *frame, BtrcShimWindow *window, void *contacts, unsigned int index);
#include "Win32TouchesPolicy.generated.h"

/* Window messages run on the UI thread. Nested dispatch from an application
 * filter must leave the outer report and any later packets in it intact. */
static WinTouchPool touchPool = {.nextDevice = 1u};
static POINTER_TOUCH_INFO pointerContacts[WIN_PAD_CONTACTS];
static bool pointerBusy;
static union {
    RAWINPUT align;
    unsigned char bytes[UINT16_MAX];
} rawBuffer;
static bool rawBusy;

typedef BOOL (WINAPI *RegisterPad)(HWND, BOOL);
static RegisterPad registerPad;
static BtrcWinGetTouchFrame padFrame;
static bool rawRegistered;

static FARPROC userFunction(HMODULE user, const char *name, WORD ordinal) {
    FARPROC function = GetProcAddress(user, name);
    return function ? function : GetProcAddress(user, MAKEINTRESOURCEA(ordinal));
}

void btrcWinTouchInit(void) {
    HMODULE user = GetModuleHandleW(L"user32.dll");
    FARPROC registration = userFunction(user, "RegisterTouchpadCapableWindow", 2689);
    FARPROC frame = userFunction(user, "GetPointerFrameTouchpadInfo", 2693);
    memcpy(&registerPad, &registration, sizeof registerPad);
    memcpy(&padFrame, &frame, sizeof padFrame);
    RAWINPUTDEVICE digitizer = {WIN_HID_DIGITIZER, WIN_HID_PAD, RIDEV_DEVNOTIFY, NULL};
    rawRegistered = RegisterRawInputDevices(&digitizer, 1, sizeof digitizer) != FALSE;
}

void btrcWinTouchAttach(BtrcShimWindow *window) {
    /* Touchscreen WM_POINTER is enabled by default. RegisterTouchWindow would
     * switch it to the legacy WM_TOUCH protocol. */
    if (registerPad && padFrame) registerPad(window->handle, TRUE);
}

int btrcShimTouchCapability(void) {
    return winTouchCapability(rawRegistered || (registerPad && padFrame));
}
const char *btrcShimTouchLimitation(void) {
    return winTouchLimitation(rawRegistered || (registerPad && padFrame));
}

static void *winPadLinks(HANDLE device, BtrcWinPad *pad, unsigned int *count) {
    UINT size = 0;
    if (GetRawInputDeviceInfoW(device, RIDI_PREPARSEDDATA, NULL, &size) == (UINT)-1 || !size) return NULL;
    pad->descriptor = malloc(size);
    HIDP_CAPS caps;
    if (!pad->descriptor || GetRawInputDeviceInfoW(device, RIDI_PREPARSEDDATA, pad->descriptor, &size) == (UINT)-1 ||
        HidP_GetCaps(pad->descriptor, &caps) != HIDP_STATUS_SUCCESS || caps.UsagePage != WIN_HID_DIGITIZER ||
        caps.Usage != WIN_HID_PAD || !caps.NumberLinkCollectionNodes) return NULL;
    ULONG links = caps.NumberLinkCollectionNodes;
    HIDP_LINK_COLLECTION_NODE *nodes = calloc(links, sizeof *nodes);
    if (!nodes || HidP_GetLinkCollectionNodes(nodes, &links, pad->descriptor) != HIDP_STATUS_SUCCESS ||
        links > caps.NumberLinkCollectionNodes) {
        free(nodes);
        return NULL;
    }
    pad->buttonCapacity = HidP_MaxUsageListLength(HidP_Input, WIN_HID_DIGITIZER, pad->descriptor);
    *count = links;
    return nodes;
}

static bool winFingerLink(const void *links, unsigned int index) {
    const HIDP_LINK_COLLECTION_NODE *node = &((const HIDP_LINK_COLLECTION_NODE *)links)[index];
    return node->LinkUsagePage == WIN_HID_DIGITIZER && node->LinkUsage == WIN_HID_FINGER && !node->IsAlias;
}

static bool winPadAxis(void *descriptor, unsigned short link, bool horizontal, WinPadAxis *axis) {
    HIDP_VALUE_CAPS caps;
    USHORT count = 1;
    if (HidP_GetSpecificValueCaps(HidP_Input, WIN_HID_DESKTOP, link, horizontal ? WIN_HID_X : WIN_HID_Y,
                                 &caps, &count, descriptor) != HIDP_STATUS_SUCCESS || count != 1) return false;
    *axis = (WinPadAxis){caps.LogicalMin, caps.LogicalMax, caps.BitSize,
                         caps.PhysicalMin, caps.PhysicalMax, caps.Units, caps.UnitsExp};
    return true;
}

static bool winUsage(const WinPadReport *report, int page, unsigned short link, int usage, unsigned int *value) {
    ULONG raw = 0;
    if (HidP_GetUsageValue(HidP_Input, (USAGE)page, link, (USAGE)usage, &raw,
                           report->pad->descriptor, report->bytes, report->length) != HIDP_STATUS_SUCCESS) return false;
    *value = raw;
    return true;
}

static bool winUsages(const WinPadReport *report, unsigned short link, unsigned int *count) {
    BtrcWinPad *pad = report->pad;
    ULONG used = pad->buttonCapacity;
    if (HidP_GetUsages(HidP_Input, WIN_HID_DIGITIZER, link, pad->buttons, &used,
                       pad->descriptor, report->bytes, report->length) != HIDP_STATUS_SUCCESS) return false;
    *count = used;
    return true;
}

static void rawInput(BtrcShimWindow *window, HRAWINPUT input) {
    UINT size = 0;
    if (GetRawInputData(input,RID_INPUT,NULL,&size,sizeof(RAWINPUTHEADER)) != 0 || size < offsetof(RAWINPUT,data.hid.bRawData)) return;
    bool shared = !rawBusy && size <= sizeof rawBuffer;
    RAWINPUT *raw = shared ? &rawBuffer.align : malloc(size);
    if (!raw) return;
    if (shared) rawBusy = true;
    UINT capacity = size;
    UINT bytes = GetRawInputData(input,RID_INPUT,raw,&size,sizeof(RAWINPUTHEADER));
    if (bytes > capacity || bytes < offsetof(RAWINPUT,data.hid.bRawData) || raw->header.dwType != RIM_TYPEHID) goto done;
    RAWHID *hid = &raw->data.hid;
    winPadReports(&touchPool, window, raw->header.hDevice, (char *)hid->bRawData,
                  bytes - offsetof(RAWINPUT,data.hid.bRawData), hid->dwSizeHid, hid->dwCount);
done:
    if (shared) rawBusy = false; else free(raw);
}

void btrcWinTouchReset(BtrcShimWindow *window) {
    winTouchReset(window);
}

static void pointerFrame(BtrcShimWindow *window, UINT32 id) {
    POINTER_INFO info;
    if (!GetPointerInfo(id,&info)) return;
    btrcWinReadTouchFrame(window, &info, info.pointerType == PT_TOUCHPAD ? padFrame : GetPointerFrameTouchInfo);
}

void btrcWinReadTouchFrame(BtrcShimWindow *window, const POINTER_INFO *info, BtrcWinGetTouchFrame readFrame) {
    if (!readFrame || (info->pointerType != PT_TOUCH && info->pointerType != PT_TOUCHPAD)) return;
    bool pad = info->pointerType == PT_TOUCHPAD;
    if (!winPointerAccept(window, info->sourceDevice, info->frameId, pad)) return;
    UINT32 count = 0;
    if (!readFrame(info->pointerId,&count,NULL) || !count) return;
    bool shared = !pointerBusy && count <= WIN_PAD_CONTACTS;
    POINTER_TOUCH_INFO *contacts = shared ? pointerContacts : calloc(count, sizeof *contacts);
    if (!contacts) return;
    if (shared) pointerBusy = true;
    UINT32 capacity = count;
    BOOL ok = readFrame(info->pointerId,&count,contacts);
    RECT device = {0}, display;
    if (!ok || count > capacity || (pad && (!GetPointerDeviceRects(info->sourceDevice,&device,&display) || device.right <= device.left || device.bottom <= device.top))) {
        goto done;
    }
    winPointerDeliver(&touchPool, window, contacts, count, info->sourceDevice, info->frameId,
                      GetTickCount64(), btrcWinScale(window->handle), pad,
                      device.left, device.top, device.right - device.left, device.bottom - device.top);
done:
    if (shared) pointerBusy = false; else free(contacts);
}

static void winReadPointer(WinPointerFrame *frame, BtrcShimWindow *window, void *contacts, unsigned int index) {
    const POINTER_INFO *p = &((const POINTER_TOUCH_INFO *)contacts)[index].pointerInfo;
    POINT location = p->ptPixelLocation;
    ScreenToClient(window->handle, &location);
    winPointerContact(frame, window, index, p->pointerId, p->dwTime,
                      (p->pointerFlags & POINTER_FLAG_CANCELED) != 0,
                      (p->pointerFlags & POINTER_FLAG_UP) != 0,
                      (p->pointerFlags & POINTER_FLAG_DOWN) != 0,
                      location.x, location.y, p->ptHimetricLocation.x, p->ptHimetricLocation.y);
}

void btrcWinObserveTouch(BtrcShimWindow *window, UINT message, WPARAM w, LPARAM l) {
    if (message == WM_INPUT) rawInput(window,(HRAWINPUT)l);
    else if (message == WM_POINTERDOWN || message == WM_POINTERUPDATE || message == WM_POINTERUP || message == WM_POINTERCAPTURECHANGED) pointerFrame(window,GET_POINTERID_WPARAM(w));
    else if (message == WM_INPUT_DEVICE_CHANGE && w == GIDC_REMOVAL) {
        winPadRemove(&touchPool, window, (HANDLE)l);
    }
}
