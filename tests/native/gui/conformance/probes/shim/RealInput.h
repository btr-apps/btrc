#ifndef BTRC_CONFORMANCE_REAL_INPUT_H
#define BTRC_CONFORMANCE_REAL_INPUT_H
/* Positions are screen pixels from the top left unless stated otherwise.
 * One backend serves a process:
 * XTest on an X display, a wlroots compositor's virtual pointer and keyboard
 * on Wayland, window messages and UI Automation on Windows, and the system's
 * input injection on Android.
 *
 * Only open on a dedicated test host or in a private headless session. */
#include <stdbool.h>

typedef struct RealInput RealInput;

struct RealInput {
    bool (*move)(double x, double y);
    bool (*button)(bool down);
    /* Notches: positive deltaY scrolls away from the user. */
    bool (*wheel)(double deltaX, double deltaY);
    /* One key of ConformanceKey, pressed and released. */
    bool (*key)(int key);
    /* Each character of UTF-8 text as its own key press. `typed` is called
     * after every step whose effect must reach the window before the next. */
    bool (*text)(const char *text, void (*typed)(void));
    /* Select the titled window for input. */
    bool (*activate)(const char *title);
    /* The window manager's close request. */
    bool (*close)(const char *title);
    /* Where the titled window's top left is on the screen, when the display
     * server tells; false when it does not (Wayland). */
    bool (*origin)(const char *title, double *x, double *y);
    /* The screen's size. */
    void (*extent)(double *width, double *height);
    /* Whether the session gives a new window the whole screen, whatever
     * size it asks for. */
    bool (*fillsScreen)(void);
    /* Whether a window keeps the whole screen whatever it later asks for. */
    bool (*keepsScreen)(void);
    /* Give the keyboard to whatever window is in front, where the session
     * does not do so itself (an X display without a window manager). Unset
     * where it does. */
    bool (*front)(void);
    /* A helper thread that sent input is about to end. Unset where a thread
     * owes the system nothing. */
    void (*leave)(void);
    /* Whether a window of another program is at a screen position, with
     * what it is in `name`. Unset where the session cannot tell. */
    bool (*covered)(double x, double y, char *name, int size);
#ifdef _WIN32
    /* Windows can address the selected window directly. Takes
     * logical content points and leaves the system pointer alone. */
    bool (*moveInWindow)(double x, double y);
#endif
};

/* NULL when the display offers no way to send input. Each exists only where
 * its display does. */
const RealInput *realInputWayland(void);
bool realInputWaylandHoldReturn(void);
bool realInputWaylandUseKeymap(int fd, unsigned bytes);
bool realInputWaylandKeycode(unsigned evdev, unsigned depressed, unsigned locked);
const RealInput *realInputX11(void);
const RealInput *realInputWin32(void);
const RealInput *realInputAndroid(void);
#endif
