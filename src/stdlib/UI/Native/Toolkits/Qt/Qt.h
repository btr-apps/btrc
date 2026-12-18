/* btrc-native-justification: abi — Qt is C++: its classes, slots and signal connections cannot cross the opaque C++ owner projection, which has no callbacks, and [[native.toolkits]] builds only native sources. */
#ifndef BTRC_TOOLKIT_QT_H
#define BTRC_TOOLKIT_QT_H
/* What the Qt toolkit module's sources share (docs/design/native-and-themed-ui.md,
 * section 8). The module is Qt 6 Widgets: each window is a QMainWindow whose
 * menu bar is the application's, and whose central widget is a canvas where
 * BTRC places real Qt widgets at the frames its own layout computed. Qt's
 * platform style draws them: Breeze on Plasma, Fusion elsewhere. A window's
 * drawn content is a Wayland subsurface below it.
 *
 * The module is written without moc: widgets are subclasses that override
 * Qt's event handlers, and signals connect to lambdas. It defines the
 * shim's functions under their own names with hidden visibility, so they
 * never meet the program's dispatcher of the same names; only
 * btrcShimToolkitEntry leaves the library. Every function belongs to the
 * thread that called btrcShimInit, except btrcShimPushWake. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
/* Qt's emit, signals and slots macros would rewrite the shim's own names. */
#define QT_NO_KEYWORDS
#include <QtCore/QList>
#include <QtCore/QPointer>
#include <QtCore/QRect>
#include <QtGui/QCursor>
#include <QtGui/QImage>
#include <QtWidgets/QMainWindow>
#include <QtWidgets/QMenu>
#include <QtWidgets/QWidget>
#include <stdlib.h>
#include <string.h>

class QTimer;
struct wl_display;
struct wl_surface;
struct wl_subsurface;
struct wl_proxy;

#pragma GCC visibility push(hidden)
#include "../../Shim/ShimToolkit.h"
#include "../KineticScroll.h"
#include "../WaylandFrames.h"

class BtrcQtCanvas;
class BtrcQtWindow;

struct BtrcShimWindow {
	unsigned int id = 0;
	BtrcQtWindow* window = nullptr;
	BtrcQtCanvas* content = nullptr;
	bool textInput = false;
	bool mapped = false;
	bool minimized = false;
	bool focused = false;
	bool fullScreen = false;
	bool fullScreenAsked = false;
	bool pointerInside = false;
	double pointerX = 0.0;
	double pointerY = 0.0;
	int width = 0;
	int height = 0;
	/* The display link: frames are wanted, and one has been asked of Qt. */
	bool frames = false;
	QTimer* frameClock = nullptr;
	unsigned long long frameSequence = 0;
	/* The GPU surface's frames thread, which beats the display link once the
	 * surface exists (Window.cpp). It reads the refresh rate in millihertz
	 * and the pixel density from here; the main thread keeps them. */
	struct BtrcWaylandFrames* presents = nullptr;
	int frameRate = 120000;
	double frameDensity = 1.0;
	/* A touchpad scroll under way, and the momentum after it, stepped by a
	 * clock of its own (KineticScroll.h). */
	bool scrolling = false;
	BtrcKineticScroll kinetic = {};
	QTimer* kineticClock = nullptr;
	/* A touchpad pinch or swipe under way (BTRC_SHIM_EVENT_TOUCH_GESTURE). */
	BtrcShimEvent gesture = {};
	/* A context menu being shown. */
	BtrcShimMenu* popupMenu = nullptr;
	/* The last picture BTRC showed under the controls. */
	QImage picture;
	/* The text input area, for the input method. */
	QRect inputArea;
	/* The GPU surface below the window (Wayland.cpp). */
	wl_display* display = nullptr;
	wl_surface* child = nullptr;
	wl_subsurface* subsurface = nullptr;
	wl_proxy* viewport = nullptr;
	struct BtrcShimChildSurface* childSurfaces = nullptr;
	/* Pointer lock and keyboard grab on Wayland (../WaylandModes.h), and
	 * the program's cursor while the held pointer is hidden. */
	struct BtrcWaylandModes* modes = nullptr;
	QCursor heldCursor;
	bool pointerHidden = false;
};

/* Window.cpp: the event queue and the windows. A push may come from any
 * thread; false when the queue is full. */
bool btrcQtPush(const BtrcShimEvent& event, const char* text = nullptr);
void btrcQtPushWindow(BtrcShimWindow* window, unsigned int type);
void btrcQtFail(const char* reason);
const QList<BtrcShimWindow*>& btrcQtWindows();
BtrcShimWindow* btrcQtWindowWithId(unsigned int id);
/* The shim's modifier mask of a Qt one. */
unsigned int btrcQtModifiers(Qt::KeyboardModifiers modifiers);
/* The shim's key, and its scancode, of a Qt key. */
unsigned int btrcQtKey(int key);
unsigned int btrcQtScancode(int key);
/* Lets Qt run what is pending without waiting. */
void btrcQtTurn();

/* Controls.cpp: a control around a widget, and the window's canvas. */
BtrcShimControl* btrcQtControlNew(unsigned int id, QWidget* widget);
QWidget* btrcQtControlWidget(BtrcShimControl* control);
BtrcShimWindow* btrcQtControlWindow(BtrcShimControl* control);
bool btrcQtControlClosed(BtrcShimControl* control);
void btrcQtControlPush(BtrcShimControl* control, unsigned int type, int data = 0, const char* text = nullptr, double value = 0.0);
/* What runs when BTRC destroys the control, before its widget goes. */
void btrcQtControlOnDestroy(BtrcShimControl* control, void (*release)(void* state), void* state);
void* btrcQtControlState(BtrcShimControl* control);
/* A control BTRC never places: a part of a composite view (a host, a
 * toolbar), whose widget the view puts where it belongs. */
BtrcShimControl* btrcQtControlNewPart(unsigned int id, QWidget* widget);
unsigned int btrcQtControlId(BtrcShimControl* control);
void btrcQtControlSetWindow(BtrcShimControl* control, BtrcShimWindow* window);
/* Queues an event of the control with every field `event` sets, and the
 * control's id and window. */
void btrcQtControlPushEvent(BtrcShimControl* control, BtrcShimEvent& event, const char* text = nullptr);
/* Straight RGBA rows as a premultiplied image Qt draws fast. */
QImage btrcQtImage(const unsigned char* rgba, int width, int height);

/* What a placement into a window's content or a host keeps: the slots of
 * the placement under way, back to front, its holes, and the slots placed
 * last time. */
struct BtrcQtPlacement {
	QList<QWidget*> placing;
	QList<QPair<int, QRect>> holes;
	QList<QPointer<QWidget>> placed;
	bool restack = false;
};

/* Controls.cpp: a placement into `container`, whose controls report
 * through `window` (null while the container is in none). */
void btrcQtPlacementBegin(BtrcQtPlacement& placement);
void btrcQtPlacementPlace(BtrcQtPlacement& placement, QWidget* container, BtrcShimWindow* window, BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void btrcQtPlacementHole(BtrcQtPlacement& placement, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void btrcQtPlacementEnd(BtrcQtPlacement& placement, QWidget* container, BtrcShimWindow* window);

/* The window's content: where each control sits in a slot at the frame
 * BTRC gave it, clipped to what its ancestors show, over the last picture
 * BTRC showed. */
class BtrcQtCanvas : public QWidget {
public:
	explicit BtrcQtCanvas(BtrcShimWindow* window);
	BtrcShimWindow* owner;
	BtrcQtPlacement placement;
	/* A view that fills the content below every slot (a split view). */
	QPointer<QWidget> base;

protected:
	void paintEvent(QPaintEvent* event) override;
	void resizeEvent(QResizeEvent* event) override;
	void moveEvent(QMoveEvent* event) override;
	void mouseMoveEvent(QMouseEvent* event) override;
	void mousePressEvent(QMouseEvent* event) override;
	void mouseReleaseEvent(QMouseEvent* event) override;
	void mouseDoubleClickEvent(QMouseEvent* event) override;
	void wheelEvent(QWheelEvent* event) override;
	void enterEvent(QEnterEvent* event) override;
	void leaveEvent(QEvent* event) override;
	void inputMethodEvent(QInputMethodEvent* event) override;
	QVariant inputMethodQuery(Qt::InputMethodQuery query) const override;
	bool event(QEvent* event) override;
};

/* A top-level window: closing it asks BTRC, and its keys reach BTRC after
 * the controls leave them. */
class BtrcQtWindow : public QMainWindow {
public:
	explicit BtrcQtWindow(BtrcShimWindow* window);
	BtrcShimWindow* owner;

protected:
	void closeEvent(QCloseEvent* event) override;
	void keyPressEvent(QKeyEvent* event) override;
	void keyReleaseEvent(QKeyEvent* event) override;
	void changeEvent(QEvent* event) override;
	void showEvent(QShowEvent* event) override;
	void hideEvent(QHideEvent* event) override;
	bool event(QEvent* event) override;
};

/* Wayland.cpp: the GPU surface below the window, and portal handles. */
bool btrcQtEnsureSurface(BtrcShimWindow* window);
void btrcQtPlaceSurface(BtrcShimWindow* window);
void btrcQtDestroySurface(BtrcShimWindow* window);
/* A dma-buf frame's buffer: its size, layout and planes, the descriptors
 * borrowed. */
struct BtrcQtDmaBuf {
	uint32_t width;
	uint32_t height;
	uint32_t fourcc;
	uint64_t modifier;
	int planes;
	int fd[4];
	uint32_t offset[4];
	uint32_t stride[4];
};

/* Wayland.cpp: a subsurface above the window where a shared frame view is,
 * which shows each frame's dma-buf with no copy and no repaint of the
 * window. Null where Qt is not on Wayland or the compositor takes no
 * dma-bufs. */
struct BtrcQtFrameLayer;
BtrcQtFrameLayer* btrcQtFrameLayerNew();
/* Shows the frame over `place`, in the widget's coordinates, cut to what
 * shows of the widget. False, and nothing shown, when a widget in front
 * covers the place or the compositor declines the buffer. */
bool btrcQtFrameLayerShow(BtrcQtFrameLayer* layer, QWidget* widget, const BtrcQtDmaBuf& frame, QRectF place);
/* Follows the widget after it moves; false, and the layer hidden, when it
 * can no longer show there. */
bool btrcQtFrameLayerPlace(BtrcQtFrameLayer* layer, QWidget* widget, QRectF place, const BtrcQtDmaBuf& frame);
void btrcQtFrameLayerHide(BtrcQtFrameLayer* layer);
void btrcQtFrameLayerFree(BtrcQtFrameLayer* layer);

/* Window.cpp: one display-link frame event, from any thread. */
void btrcQtDisplayFrame(BtrcShimWindow* window);
/* Runs the display link the way the window can now: after the GPU surface
 * comes or goes, or the window's screen changes. */
void btrcQtLinkDisplay(BtrcShimWindow* window);
/* Pointer lock and keyboard grab, when Qt runs on Wayland. */
void btrcQtModesCreate(BtrcShimWindow* window);
void btrcQtModesRequest(BtrcShimWindow* window, int mode, bool on);

/* Menus.cpp. */
void btrcQtAttachMenuBar(BtrcShimWindow* window);
void btrcQtForgetWindowMenus(BtrcShimWindow* window);
void btrcQtBuildMenu(QMenu* menu, const BtrcShimMenu* tree, unsigned int window);

/* External.cpp: runs the pollers other libraries registered. Returns how
 * long the loop may sleep for them in milliseconds, or -1. */
int btrcQtRunPollers();

/* The optional families. */
extern const BtrcShimCanvasFamily btrcQtCanvasFamily;
extern const BtrcShimSharedFrameFamily btrcQtSharedFrameFamily;
extern const BtrcShimExternalFamily btrcQtExternalFamily;
extern const BtrcShimPortalFamily btrcQtPortalFamily;
/* Views.cpp: the composite views. */
extern const BtrcShimHostFamily btrcQtHostFamily;
extern const BtrcShimToolbarFamily btrcQtToolbarFamily;
extern const BtrcShimToolbarSearchFamily btrcQtToolbarSearchFamily;
extern const BtrcShimToolbarFocusFamily btrcQtToolbarFocusFamily;
extern const BtrcShimSplitFamily btrcQtSplitFamily;
extern const BtrcShimTableFamily btrcQtTableFamily;
extern const BtrcShimPopoverFamily btrcQtPopoverFamily;
extern const BtrcShimDialogFamily btrcQtDialogFamily;
extern const BtrcShimTabsFamily btrcQtTabsFamily;
extern const BtrcShimBackdropFamily btrcQtBackdropFamily;
extern const BtrcShimChildSurfaceFamily btrcQtChildSurfaceFamily;
extern const BtrcShimSwitchFamily btrcQtSwitchFamily;
extern const BtrcShimPictureCropFamily btrcQtPictureCropFamily;
extern const BtrcShimSegmentedFamily btrcQtSegmentedFamily;
#pragma GCC visibility pop
#endif
