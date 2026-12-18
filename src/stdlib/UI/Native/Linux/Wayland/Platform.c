/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
/* The desktop GUI shim owns one event loop per process. Only its wake
 * operation crosses threads, as permitted by the wire transport. */
#define _POSIX_C_SOURCE 200809L
#include "../../Shim/ShimBuiltinNames.h"
#include "Platform.h"
#include "WaylandAlert.h"
#include "Accessibility.h"
#include "WirePrivate.h"
#include "Client.h"
#include "Clipboard.h"
#include "TextField.h"
#include "../../Shim/ShimInjectUtil.h"
#include "../../Shim/FolderDialogAdapter.h"
#include "../../Shim/ShimAccessibility.h"
#include "../../EmbeddedWebHost/BtrcEmbeddedWebHost.h"
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static _Atomic(BtrcWaylandDisplay *) display;
static BtrcShimWindow *windows;
static pthread_t thread;
static int openError;
static bool disconnected;
static int (*accessibilityService)(int *, int *);
static BtrcShimLiveResizeFn liveResizeCallback;
typedef struct {
    int (*poll)(void *);
    void *context;
} ExternalPoller;
enum { EXTERNAL_POLLER_CAPACITY = 8 };
static ExternalPoller externalPollers[EXTERNAL_POLLER_CAPACITY];
static size_t externalPollerCount;

void btrcShimExternalRegisterPoller(int (*poll)(void *context), void *context) {
    if (!poll) { return; }
    for (size_t i = 0; i < externalPollerCount; i++) {
        if (externalPollers[i].poll == poll && externalPollers[i].context == context) { return; }
    }
    if (externalPollerCount < EXTERNAL_POLLER_CAPACITY) {
        externalPollers[externalPollerCount++] = (ExternalPoller){poll, context};
    }
}

static int runExternalPollers(void) {
    int wait = -1;
    for (size_t i = 0; i < externalPollerCount; i++) {
        int next = externalPollers[i].poll(externalPollers[i].context);
        if (next >= 0 && (wait < 0 || next < wait)) { wait = next; }
    }
    return wait;
}

void btrcWaylandAccessibilityInstall(int (*service)(int *, int *)) {
    accessibilityService = service;
    if (display) { display->accessibilityService = service; }
}

void btrcShimSetLiveResizeCallback(BtrcShimLiveResizeFn callback) {
    liveResizeCallback = callback;
    BtrcWaylandDisplay *current = display;
    if (current) { current->liveResize = callback; }
}

static BtrcWaylandClipboard *currentClipboard(void) { return btrcWaylandActiveClipboard(display); }

bool btrcShimInit(void) {
    if (display) { return !disconnected; }
    BtrcWaylandDisplay *opened = btrcWaylandDisplayOpen();
    if (!opened) { openError = errno; return false; }
    thread = pthread_self();
    opened->editContext = btrcWaylandSceneEditContext;
    opened->deleteAround = btrcWaylandSceneDeleteAround;
    opened->accessibilityChanged = btrcWaylandAccessibilityChanged;
    opened->accessibilityService = accessibilityService;
    opened->routeInput = btrcWaylandSceneInput;
    opened->liveResize = liveResizeCallback;
    display = opened;
    btrcWaylandSetCurrentClipboardProvider(currentClipboard);
    return true;
}

bool btrcShimIsMainThread(void) { return !display || pthread_equal(thread, pthread_self()); }

const char *btrcShimError(void) {
    return display ? btrcWaylandDisplayError(display) : (openError ? strerror(openError) : "");
}

unsigned long long btrcShimTicksNS(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (unsigned long long)now.tv_sec * 1000000000 + (unsigned long long)now.tv_nsec;
}

BtrcShimWindow *btrcWaylandPlatformWindows(void) { return windows; }
BtrcWaylandDisplay *btrcWaylandPlatformDisplay(void) { return disconnected ? NULL : display; }

static BtrcShimWindow **windowHead(void) { return &windows; }
static BtrcWaylandDisplay *publishedDisplay(void) { return display; }
static bool platformDisconnected(void) { return disconnected; }

static void releaseSurfaces(BtrcShimWindow *window) {
    if (!window->releaseChildSurfaces) { return; }
    window->releaseChildSurfaces(window);
    window->releaseChildSurfaces = NULL;
    window->childSurfaces = NULL;
}

static void platformQuit(BtrcShimEvent *event) {
    disconnected = true;
    *event = (BtrcShimEvent){.type = BTRC_SHIM_EVENT_QUIT};
}

#include "PlatformPolicy.generated.h"

void btrcShimWindowSafeAreaInsets(BtrcShimWindow *w, double *top, double *bottom, double *left, double *right) {
    (void)w;
    if (top) { *top = 0.0; }
    if (bottom) { *bottom = 0.0; }
    if (left) { *left = 0.0; }
    if (right) { *right = 0.0; }
}

/* Linux file and folder selection use org.freedesktop.portal.FileChooser via
 * Linux.PortalFilePickerProvider; Wayland has no built-in chooser. */
BtrcShimFileDialog *btrcShimFileDialogOpen(BtrcShimWindow *window, int mode, const char *title, const char *initialDirectory, const char *defaultName, const char *filters, bool canCreateDirectories) {
    (void)window;
    (void)mode;
    (void)title;
    (void)initialDirectory;
    (void)defaultName;
    (void)filters;
    (void)canCreateDirectories;
    return NULL;
}
int btrcShimFileDialogState(BtrcShimFileDialog *dialog) { (void)dialog; return 4; }
int btrcShimFileDialogPathCount(const BtrcShimFileDialog *dialog) { (void)dialog; return 0; }
const char *btrcShimFileDialogPathAt(const BtrcShimFileDialog *dialog, int index) { (void)dialog; (void)index; return ""; }
void btrcShimFileDialogRelease(BtrcShimFileDialog *dialog) { (void)dialog; }

bool btrcWaylandQueuePush(const BtrcShimEvent *event, const char *text) {
    BtrcWaylandDisplay *current = display;
    return current && btrcWaylandDisplayPushDirect(current, event, text);
}
int btrcWaylandQueueCount(unsigned int firstType, unsigned int lastType) {
    BtrcWaylandDisplay *current = display;
    return current ? btrcWaylandDisplayQueued(current, firstType, lastType) : 0;
}
void btrcWaylandQueueFlush(void) {
    BtrcWaylandDisplay *current = display;
    if (current) { btrcWaylandDisplayFlush(current); }
}
void btrcWaylandQueueFilter(bool (*accept)(const BtrcShimEvent *event)) {
    BtrcWaylandDisplay *current = display;
    if (current) { btrcWaylandDisplayFilter(current, accept); }
}

int btrcShimAutomationDisplay(void) { return display ? BTRC_SHIM_DISPLAY_WAYLAND : BTRC_SHIM_DISPLAY_NONE; }

int btrcShimTouchCapability(void) { return BTRC_SHIM_TOUCH_SUPPORTS_DIRECT; }
const char* btrcShimTouchLimitation(void) {
    return "Wayland exposes trackpad gestures but no raw trackpad contacts";
}

static bool btrcWaylandInjectEmit(void *ctx, const BtrcShimEvent *event, const char *text) {
    (void)ctx;
    return platformInject(display, event, text, BTRC_SHIM_EVENT_CONTROL_ACTIVATED);
}

bool btrcShimInjectClick(unsigned int windowId, double x, double y, int button, int clickCount) {
    if (!platformWindow(windowId)) { return false; }
    return btrcShimEmitClickEvents(btrcWaylandInjectEmit, NULL, windowId, x, y, button, clickCount);
}

bool btrcShimInjectDrag(unsigned int windowId, double fromX, double fromY, double toX, double toY, int steps) {
    if (!platformWindow(windowId)) { return false; }
    return btrcShimEmitDragEvents(btrcWaylandInjectEmit, NULL, windowId, fromX, fromY, toX, toY, steps);
}

bool btrcShimInjectScroll(unsigned int windowId, double x, double y, double dx, double dy, bool momentum) {
    if (!platformWindow(windowId)) { return false; }
    return btrcShimEmitScrollEvents(btrcWaylandInjectEmit, NULL, windowId, x, y, dx, dy, momentum);
}

bool btrcShimInjectTwoFingerSwipe(unsigned int windowId, double x, double y, double dx, double dy, int steps) {
    if (!platformWindow(windowId)) { return false; }
    double nowSec = (double)btrcShimTicksNS() / 1e9;
    return btrcShimEmitTwoFingerSwipeEvents(btrcWaylandInjectEmit, NULL, windowId, x, y, dx, dy, steps, nowSec);
}

bool btrcShimInjectPinch(unsigned int windowId, double x, double y, double magnification, int steps) {
    if (!platformWindow(windowId)) { return false; }
    double nowSec = (double)btrcShimTicksNS() / 1e9;
    return btrcShimEmitPinchEvents(btrcWaylandInjectEmit, NULL, windowId, x, y, magnification, steps, nowSec);
}

bool btrcShimInjectKey(unsigned int windowId, const char *keyName, const char *text, unsigned int modifiers) {
    if (!platformWindow(windowId)) { return false; }
    return btrcShimEmitKeyEvents(btrcWaylandInjectEmit, NULL, windowId, keyName, text, modifiers);
}
