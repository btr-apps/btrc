/* btrc-native-justification: abi — the GTK toolkit module fills the shim's C function table and connects GObject signals through type-erased GCallback, and [[native.toolkits]] builds only native sources, so it stays a dlopen'd C library that hosts without GTK can skip. */
#ifndef BTRC_TOOLKIT_GTK_H
#define BTRC_TOOLKIT_GTK_H
/* What the GTK toolkit module's sources share (docs/design/native-and-themed-ui.md,
 * section 8). The module is GTK 4 with libadwaita: each window is an
 * AdwWindow with an AdwHeaderBar over an AdwToastOverlay, and inside that a
 * canvas where BTRC places real GTK widgets at the frames its own layout
 * computed. A window's drawn content is a Wayland subsurface below it.
 *
 * The module defines the shim's functions under their own names with hidden
 * visibility, so they never meet the program's dispatcher of the same names;
 * only btrcShimToolkitEntry leaves the library. Every function belongs to
 * the thread that called btrcShimInit, except btrcShimPushWake. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
/* GTK's headers are not pedantic C11, and modules build with -pedantic-errors. */
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wpedantic"
#include <adwaita.h>
#include <gdk/gdkkeysyms.h>
#ifdef GDK_WINDOWING_WAYLAND
#include <gdk/wayland/gdkwayland.h>
#include <wayland-client.h>
#endif
#ifdef GDK_WINDOWING_X11
#include <gdk/x11/gdkx.h>
#endif
#pragma GCC diagnostic pop
#include <math.h>
#include <stdlib.h>
#include <string.h>

#pragma GCC visibility push(hidden)
#include "../../Shim/ShimToolkit.h"
#include "../KineticScroll.h"
#include "../WaylandFrames.h"

struct BtrcShimWindow {
	unsigned int id;
	GtkWidget* window;
	GtkWidget* header;
	/* The header bar's primary menu, when the application has a menu bar. */
	GtkWidget* primaryMenu;
	GtkWidget* toasts;
	/* The canvas: the window's content. */
	GtkWidget* content;
	GtkIMContext* input;
	GtkEventController* keys;
	/* The application menu's shortcuts, in this window. */
	GtkEventController* shortcuts;
	bool textInput;
	bool mapped;
	bool minimized;
	bool pointerInside;
	double pointerX;
	double pointerY;
	int width;
	int height;
	int minimumWidth;
	int minimumHeight;
	int chromeWidth;
	int chromeHeight;
	bool chromeMeasured;
	/* The display link (Window.c): whether it runs, the frame clock's tick
	 * callback before the GPU surface exists, and the GPU surface's frames
	 * thread after. That thread reads the refresh rate in millihertz and the
	 * pixel density from here; the main thread keeps them. */
	guint tick;
	bool linked;
	struct BtrcWaylandFrames* frames;
	int frameRate;
	double frameDensity;
	/* A touchpad scroll under way, and the momentum after it, stepped by
	 * a tick callback of its own. */
	bool scrolling;
	/* The fingers lifted and GTK has not yet said how fast they went. */
	bool lifted;
	BtrcKineticScroll kinetic;
	guint kineticTick;
	/* A touchpad pinch or swipe under way (BTRC_SHIM_EVENT_TOUCH_GESTURE). */
	BtrcShimEvent gesture;
	unsigned long long frameSequence;
	/* Modes: on now, and asked for and not yet answered. */
	bool fullScreen;
	bool fullScreenAsked;
	bool keyboardGrab;
	bool keyboardGrabAsked;
	/* Pointer lock, and on Wayland the keyboard grab too (WaylandModes.h). */
	struct BtrcWaylandModes* modes;
	/* The cursor the program set, shown again when the pointer is let go. */
	GdkCursor* heldCursor;
	bool pointerHidden;
	/* A picture cursor, kept while it is shown. */
	GdkTexture* cursorPicture;
	double cursorScale;
	int cursorHotX;
	int cursorHotY;
	/* A context menu being shown. */
	GtkWidget* popup;
	BtrcShimMenu* popupMenu;
	gulong popupClosed;
	/* The last picture BTRC showed under the controls, for captures. */
	unsigned char* picture;
	int pictureWidth;
	int pictureHeight;
#ifdef GDK_WINDOWING_WAYLAND
	struct wl_display* display;
	struct wl_surface* child;
	struct wl_subsurface* subsurface;
	struct wl_proxy* viewport;
	struct BtrcShimChildSurface* childSurfaces;
#endif
};

/* Window.c: the event queue and the windows. A push may come from any
 * thread; false when the queue is full. */
bool btrcGtkPush(const BtrcShimEvent* event, const char* text);
void btrcGtkPushWindow(BtrcShimWindow* window, unsigned int type);
/* The module's last failure, for btrcShimError. */
void btrcGtkFail(const char* reason);
GList* btrcGtkWindowList(void);
BtrcShimWindow* btrcGtkWindowWithId(unsigned int id);
/* Turns the main context once without blocking, or sleeps a little. */
void btrcGtkTurn(void);

/* Controls.c: a control around a widget. */
BtrcShimControl* btrcGtkControlNew(unsigned int id, GtkWidget* widget);
GtkWidget* btrcGtkControlWidget(BtrcShimControl* control);
/* The window whose canvas shows the control, or NULL. */
BtrcShimWindow* btrcGtkControlWindow(BtrcShimControl* control);
bool btrcGtkControlClosed(BtrcShimControl* control);
void btrcGtkControlPushText(BtrcShimControl* control, unsigned int type, int data, const char* text);
/* What runs when BTRC destroys the control, before its widget leaves. */
void btrcGtkControlOnDestroy(BtrcShimControl* control, void (*release)(void* state), void* state);
void* btrcGtkControlState(BtrcShimControl* control);
/* Put another widget in the control's place; the control then holds it. */
void btrcGtkControlReplaceWidget(BtrcShimControl* control, GtkWidget* widget);
/* A control BTRC never places: a part of a composite view (a host, a
 * toolbar), whose widget the view puts where it belongs. The control holds
 * a reference to the widget until it is destroyed. */
BtrcShimControl* btrcGtkControlNewPart(unsigned int id, GtkWidget* widget);
unsigned int btrcGtkControlId(BtrcShimControl* control);
/* The slot BTRC places, or NULL for a part. */
GtkWidget* btrcGtkControlSlot(BtrcShimControl* control);
void btrcGtkControlSetWindow(BtrcShimControl* control, BtrcShimWindow* window);
/* Queues an event of the control with every field `event` sets, and the
 * control's id and window. */
void btrcGtkControlPushEvent(BtrcShimControl* control, BtrcShimEvent* event, const char* text);

/* Canvas.c: the window's content, where each control sits in a slot at the
 * frame BTRC gave it, clipped to what its ancestors show. */
GtkWidget* btrcGtkCanvasNew(void);
GtkWidget* btrcGtkSlotNew(GtkWidget* control);
void btrcGtkSlotSetChild(GtkWidget* slot, GtkWidget* control);
void btrcGtkCanvasBegin(GtkWidget* canvas);
void btrcGtkCanvasPlace(GtkWidget* canvas, GtkWidget* slot, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void btrcGtkCanvasPlaceHole(GtkWidget* canvas, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void btrcGtkCanvasEnd(GtkWidget* canvas);
bool btrcGtkSlotPlaced(GtkWidget* slot);
void btrcGtkCanvasSettle(GtkWidget* canvas);
void btrcGtkCanvasSnapshotControls(GtkWidget* canvas, GtkSnapshot* snapshot);
void btrcGtkCanvasSetPicture(GtkWidget* canvas, const unsigned char* pixels, int width, int height);
void btrcGtkCanvasAwaitLayout(GtkWidget* canvas);
void btrcGtkCanvasSetBase(GtkWidget* canvas, GtkWidget* base, GPtrArray* inner);
void btrcGtkCanvasSetNatural(GtkWidget* canvas, int width, int height);
void btrcGtkCanvasExtent(GtkWidget* canvas, int* width, int* height);

/* Surface.c: the GPU surface below the window. */
bool btrcGtkEnsureSurface(BtrcShimWindow* window);
void btrcGtkPlaceSurface(BtrcShimWindow* window);
void btrcGtkDestroySurface(BtrcShimWindow* window);
/* Window.c: one display-link frame event, from any thread. */
void btrcGtkDisplayFrame(BtrcShimWindow* window);
/* Runs the display link the way the window can now: after the GPU surface
 * comes or goes, or the window's monitor changes. */
void btrcGtkLinkDisplay(BtrcShimWindow* window);

/* Menus.c. */
void btrcGtkAttachMenuBar(BtrcShimWindow* window);
void btrcGtkForgetWindowMenus(BtrcShimWindow* window);
/* A menu button showing `tree`, built afresh each time it opens, whose
 * choices report as the window's menu (Menu.h). */
GtkWidget* btrcGtkMenuButton(BtrcShimMenu* tree, BtrcShimControl* owner);

/* External.c: runs the pollers other libraries registered. Returns how
 * long the loop may sleep for them in milliseconds, or -1 for as long as it
 * likes. */
int btrcGtkRunPollers(void);

/* The optional families. */
extern const BtrcShimCanvasFamily btrcGtkCanvasFamily;
extern const BtrcShimSharedFrameFamily btrcGtkSharedFrameFamily;
extern const BtrcShimExternalFamily btrcGtkExternalFamily;
extern const BtrcShimPortalFamily btrcGtkPortalFamily;
/* Views.c: the composite views. */
extern const BtrcShimHostFamily btrcGtkHostFamily;
extern const BtrcShimToolbarFamily btrcGtkToolbarFamily;
extern const BtrcShimToolbarSearchFamily btrcGtkToolbarSearchFamily;
extern const BtrcShimToolbarFocusFamily btrcGtkToolbarFocusFamily;
extern const BtrcShimSplitFamily btrcGtkSplitFamily;
extern const BtrcShimTableFamily btrcGtkTableFamily;
extern const BtrcShimPopoverFamily btrcGtkPopoverFamily;
extern const BtrcShimDialogFamily btrcGtkDialogFamily;
extern const BtrcShimTabsFamily btrcGtkTabsFamily;
extern const BtrcShimBackdropFamily btrcGtkBackdropFamily;
extern const BtrcShimChildSurfaceFamily btrcGtkChildSurfaceFamily;
extern const BtrcShimSwitchFamily btrcGtkSwitchFamily;
extern const BtrcShimPictureCropFamily btrcGtkPictureCropFamily;
extern const BtrcShimSegmentedFamily btrcGtkSegmentedFamily;
#pragma GCC visibility pop
#endif
