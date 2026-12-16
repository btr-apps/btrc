#include "../Shim/ShimBuiltinNames.h"
#include "Win32ShimPrivate.h"
#include <hidsdi.h>
#include <hidpi.h>
#include <stddef.h>
#include <stdint.h>
#include "Win32TouchesPolicy.generated.h"

/* Window messages run on the UI thread. Nested dispatch from an application
 * filter must leave the outer report and any later packets in it intact. */
static WinTouchPool touchPool;
static POINTER_TOUCH_INFO pointerContacts[WIN_PAD_CONTACTS];
static bool pointerBusy;
static union {
    RAWINPUT align;
    unsigned char bytes[UINT16_MAX];
} rawBuffer;
static bool rawBusy;

/* The digitizer/contact usages in Windows Precision Touchpad Collection.
 * A hybrid device starts a scan with its total count and continues the same
 * scan in later HID reports whose count is zero. */
enum { DIGITIZER = 0x0d, PAD = 0x05, FINGER = 0x22, TIP = 0x42, CONTACT_ID = 0x51,
       CONTACT_COUNT = 0x54, SCAN_TIME = 0x56, DESKTOP = 1, AXIS_X = 0x30, AXIS_Y = 0x31 };
typedef struct {
    USHORT link;
    HIDP_VALUE_CAPS x, y;
} FingerCollection;

typedef struct BtrcWinPad {
    struct BtrcWinPad *next;
    HANDLE device;
    WinPadState state;
    PHIDP_PREPARSED_DATA descriptor;
    FingerCollection *fingers;
    int fingerCount;
    USAGE *buttons;
    ULONG buttonCapacity;
} BtrcWinPad;

typedef BOOL (WINAPI *RegisterPad)(HWND, BOOL);
static RegisterPad registerPad;
static BtrcWinGetTouchFrame padFrame;
static bool rawRegistered;
static unsigned nextDevice = 1;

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
    RAWINPUTDEVICE digitizer = {DIGITIZER, PAD, RIDEV_DEVNOTIFY, NULL};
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

static double dimension(const HIDP_VALUE_CAPS *axis) {
    return winPadDimension((double)axis->PhysicalMax - axis->PhysicalMin,
                           (double)axis->LogicalMax - axis->LogicalMin, axis->Units, axis->UnitsExp);
}

static void freePad(BtrcWinPad *pad) {
    free(pad->descriptor);
    free(pad->buttons); free(pad->fingers); free(pad);
}

static BtrcWinPad *openPad(HANDLE device) {
    UINT size = 0;
    if (GetRawInputDeviceInfoW(device, RIDI_PREPARSEDDATA, NULL, &size) == (UINT)-1 || !size) return NULL;
    BtrcWinPad *p = calloc(1, sizeof *p);
    if (!p) return NULL;
    p->descriptor = malloc(size);
    HIDP_CAPS caps;
    if (!p->descriptor || GetRawInputDeviceInfoW(device, RIDI_PREPARSEDDATA, p->descriptor, &size) == (UINT)-1 ||
        HidP_GetCaps(p->descriptor, &caps) != HIDP_STATUS_SUCCESS || caps.UsagePage != DIGITIZER || caps.Usage != PAD) goto failed;
    ULONG links = caps.NumberLinkCollectionNodes;
    HIDP_LINK_COLLECTION_NODE *nodes = calloc(links, sizeof *nodes);
    p->fingers = calloc(links, sizeof *p->fingers);
    if (!nodes || !p->fingers || HidP_GetLinkCollectionNodes(nodes, &links, p->descriptor) != HIDP_STATUS_SUCCESS) {
        free(nodes); goto failed;
    }
    for (ULONG i = 1; i < links; i++) {
        if (nodes[i].LinkUsagePage != DIGITIZER || nodes[i].LinkUsage != FINGER || nodes[i].IsAlias) continue;
        FingerCollection *f = &p->fingers[p->fingerCount];
        f->link = (USHORT)i;
        USHORT nx = 1, ny = 1;
        if (HidP_GetSpecificValueCaps(HidP_Input, DESKTOP, f->link, AXIS_X, &f->x, &nx, p->descriptor) != HIDP_STATUS_SUCCESS ||
            HidP_GetSpecificValueCaps(HidP_Input, DESKTOP, f->link, AXIS_Y, &f->y, &ny, p->descriptor) != HIDP_STATUS_SUCCESS ||
            f->x.LogicalMax <= f->x.LogicalMin || f->y.LogicalMax <= f->y.LogicalMin) continue;
        p->fingerCount++;
    }
    free(nodes);
    p->buttonCapacity = HidP_MaxUsageListLength(HidP_Input, DIGITIZER, p->descriptor);
    p->buttons = calloc(p->buttonCapacity, sizeof *p->buttons);
    if (!p->fingerCount || !p->buttons || !p->buttonCapacity) goto failed;
    p->device = device; p->state.serial = nextDevice++;
    p->state.width = dimension(&p->fingers[0].x); p->state.height = dimension(&p->fingers[0].y);
    return p;
failed:
    freePad(p); return NULL;
}

static double normalize(ULONG raw, const HIDP_VALUE_CAPS *axis) {
    return winPadCoordinate(raw, axis->LogicalMin, axis->LogicalMax, axis->BitSize);
}

static void readReport(BtrcShimWindow *window, BtrcWinPad *p, char *report, ULONG length) {
    ULONG count = 0, scan = 0;
    if (HidP_GetUsageValue(HidP_Input,DIGITIZER,0,CONTACT_COUNT,&count,p->descriptor,report,length) != HIDP_STATUS_SUCCESS) return;
    HidP_GetUsageValue(HidP_Input,DIGITIZER,0,SCAN_TIME,&scan,p->descriptor,report,length);
    if (!winPadBegin(&p->state, count, scan)) return;
    for (int i = 0; i < p->fingerCount; i++) {
        FingerCollection *f = &p->fingers[i];
        ULONG id=0, x=0, y=0, buttons=p->buttonCapacity;
        if (HidP_GetUsageValue(HidP_Input,DIGITIZER,f->link,CONTACT_ID,&id,p->descriptor,report,length) != HIDP_STATUS_SUCCESS ||
            HidP_GetUsageValue(HidP_Input,DESKTOP,f->link,AXIS_X,&x,p->descriptor,report,length) != HIDP_STATUS_SUCCESS ||
            HidP_GetUsageValue(HidP_Input,DESKTOP,f->link,AXIS_Y,&y,p->descriptor,report,length) != HIDP_STATUS_SUCCESS ||
            HidP_GetUsages(HidP_Input,DIGITIZER,f->link,p->buttons,&buttons,p->descriptor,report,length) != HIDP_STATUS_SUCCESS) continue;
        bool down = winPadTip(p->buttons, buttons, TIP);
        if (winPadAdd(&p->state, id, down, normalize(x, &f->x), normalize(y, &f->y))) {
            winPadEmit(&touchPool, &p->state, window->id, false);
            return;
        }
    }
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
    if (!hid->dwSizeHid || (uint64_t)hid->dwSizeHid * hid->dwCount > bytes - offsetof(RAWINPUT,data.hid.bRawData)) goto done;
    BtrcWinPad *p = window->pads;
    while (p && p->device != raw->header.hDevice) p = p->next;
    if (!p) {
        p = openPad(raw->header.hDevice);
        if (!p) goto done;
        p->next = window->pads; window->pads = p;
    }
    /* A pointer-delivered gesture that started before the HID collection was
     * seen keeps that source until its last contact lifts. */
    if (!window->pointerPadActive) {
        for (ULONG i = 0; i < hid->dwCount; i++) readReport(window,p,(char *)hid->bRawData+(size_t)i*hid->dwSizeHid,hid->dwSizeHid);
    }
done:
    if (shared) rawBusy = false; else free(raw);
}

void btrcWinTouchReset(BtrcShimWindow *window) {
    while (window->pads) {
        BtrcWinPad *p = window->pads;
        window->pads = p->next; freePad(p);
    }
    window->pointerPadActive = false;
    window->lastPointerDevice = NULL;
}

static void pointerFrame(BtrcShimWindow *window, UINT32 id) {
    POINTER_INFO info;
    if (!GetPointerInfo(id,&info)) return;
    btrcWinReadTouchFrame(window, &info, info.pointerType == PT_TOUCHPAD ? padFrame : GetPointerFrameTouchInfo);
}

void btrcWinReadTouchFrame(BtrcShimWindow *window, const POINTER_INFO *info, BtrcWinGetTouchFrame readFrame) {
    if (!readFrame || (info->pointerType != PT_TOUCH && info->pointerType != PT_TOUCHPAD)) return;
    bool pad = info->pointerType == PT_TOUCHPAD;
    if (pad && !window->pointerPadActive) {
        for (BtrcWinPad *device = window->pads; device; device = device->next) if (device->state.delivered) return;
    }
    if (!winPointerAccept(window, info->sourceDevice, info->frameId)) return;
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
    BtrcShimEvent *events = winBorrowEvents(&touchPool, count);
    if (events) {
        WinPointerFrame frame;
        winPointerBegin(&frame, window, info->sourceDevice, info->frameId, events, count,
                        GetTickCount64(), btrcWinScale(window->handle), pad,
                        device.left, device.top, device.right - device.left, device.bottom - device.top);
        for (UINT32 i = 0; i < count; i++) {
            POINTER_INFO *p = &contacts[i].pointerInfo;
            POINT location = p->ptPixelLocation;
            ScreenToClient(window->handle, &location);
            winPointerContact(&frame, window, i, p->pointerId, p->dwTime,
                              (p->pointerFlags & POINTER_FLAG_CANCELED) != 0,
                              (p->pointerFlags & POINTER_FLAG_UP) != 0,
                              (p->pointerFlags & POINTER_FLAG_DOWN) != 0,
                              location.x, location.y, p->ptHimetricLocation.x, p->ptHimetricLocation.y);
        }
        winPointerFinish(&touchPool, &frame, window);
    }
done:
    if (shared) pointerBusy = false; else free(contacts);
}

void btrcWinObserveTouch(BtrcShimWindow *window, UINT message, WPARAM w, LPARAM l) {
    if (message == WM_INPUT) rawInput(window,(HRAWINPUT)l);
    else if (message == WM_POINTERDOWN || message == WM_POINTERUPDATE || message == WM_POINTERUP || message == WM_POINTERCAPTURECHANGED) pointerFrame(window,GET_POINTERID_WPARAM(w));
    else if (message == WM_INPUT_DEVICE_CHANGE && w == GIDC_REMOVAL) {
        for (BtrcWinPad **at = &window->pads; *at; at = &(*at)->next) {
            BtrcWinPad *p = *at;
            if (p->device == (HANDLE)l) {
                *at = p->next;
                winPadEmit(&touchPool, &p->state, window->id, true);
                freePad(p);
                break;
            }
        }
    }
}
