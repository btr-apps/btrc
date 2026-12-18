/* btrc-native-justification: abi — Qt is C++: its classes, slots and signal connections cannot cross the opaque C++ owner projection, which has no callbacks, and [[native.toolkits]] builds only native sources. */
/* The Qt toolkit's windows and its event queue.
 *
 * Qt's events are flattened into one queue of plain events. BTRC polls it
 * each turn, so its own dispatch runs between Qt's event handlers and never
 * inside one. */
#include "Qt.h"
#include "../WaylandModes.h"
#include "../../Shim/ShimInjectUtil.h"
#include <QtCore/QAbstractEventDispatcher>
#include <QtCore/QCoreApplication>
#include <QtCore/QElapsedTimer>
#include <QtCore/QMutex>
#include <QtCore/QThread>
#include <QtCore/QTimer>
#include <QtGui/QClipboard>
#include <QtGui/QCursor>
#include <QtGui/QFontDatabase>
#include <QtGui/QFontMetricsF>
#include <QtGui/QGuiApplication>
#include <QtGui/QInputMethod>
#include <QtGui/QKeyEvent>
#include <QtGui/QPalette>
#include <QtGui/QPainter>
#include <QtGui/QPixmap>
#include <QtGui/QScreen>
#include <QtGui/QStyleHints>
#include <QtGui/QWindow>
#include <QtWidgets/QAbstractButton>
#include <QtWidgets/QAbstractSpinBox>
#include <QtWidgets/QApplication>
#include <QtWidgets/QLineEdit>
#include <QtWidgets/QMenuBar>
#include <QtWidgets/QPlainTextEdit>
#include <QtWidgets/QStyle>
#include <QtWidgets/QTextEdit>
#include <atomic>
#include <math.h>

#include "../ToolkitPicture.generated.h"

namespace {

long long clockMicros() { return (long long)(btrcShimTicksNS() / 1000ULL); }
int runPollers() { return btrcQtRunPollers(); }
void turn() { btrcQtTurn(); }
int pop(void* data);
void awaitContext(int milliseconds) {
	static QTimer* waking;
	if (waking == nullptr) {
		waking = new QTimer;
		waking->setSingleShot(true);
		waking->setTimerType(Qt::PreciseTimer);
	}
	if (milliseconds >= 0) { waking->start(milliseconds); }
	QCoreApplication::processEvents(QEventLoop::WaitForMoreEvents);
	waking->stop();
	QCoreApplication::sendPostedEvents();
}
#include "../ToolkitEvents.generated.h"

} // namespace

static BtrcShimLiveResizeFn liveResize;
static void nativeLiveResize(unsigned int id, int width, int height) {
	if (liveResize != nullptr) { liveResize(id, width, height); }
}
static void nativePlaceWindow(BtrcShimWindow* window) { btrcQtPlaceSurface(window); }
static void nativeLinkDisplay(BtrcShimWindow* window) { btrcQtLinkDisplay(window); }
static bool enqueueWindowEvent(const BtrcShimEvent* event, const char* text) { return btrcQtPush(*event, text); }
static void nativeFullScreen(BtrcShimWindow* window, bool on) {
	if (on) { window->window->setWindowState(window->window->windowState() | Qt::WindowFullScreen); }
	else { window->window->setWindowState(window->window->windowState() & ~Qt::WindowFullScreen); }
}
static void setMomentumClock(BtrcShimWindow* window, bool active);
static void nativeWaylandRequest(BtrcShimWindow* window, int mode, bool on) { btrcQtModesRequest(window, mode, on); }
static BtrcShimWindow* nativeWindowWithId(unsigned int id) { return btrcQtWindowWithId(id); }
static bool nativeClickButton(BtrcShimWindow* window, double x, double y);
static void nativeTextInput(BtrcShimWindow* window, bool enabled);
static void nativePixelCursor(BtrcShimWindow* window, const unsigned char* rgba, int width, int height, int hotX, int hotY, double scale);
static unsigned char* nativeCopyPicture(BtrcShimWindow* window, int width, int height);
static BtrcShimInjectEmitFn windowEmitter(void);
#include "../ToolkitWindow.generated.h"
static BtrcShimInjectEmitFn windowEmitter(void) { return injected; }

static double seconds() { return (double)btrcShimTicksNS() / 1e9; }
#include "QtWindowPolicy.generated.h"

static const WindowKeys nativeKeys = {
	.escape = Qt::Key_Escape,
	.enter = Qt::Key_Return,
	.keypadEnter = Qt::Key_Enter,
	.left = Qt::Key_Left,
	.right = Qt::Key_Right,
	.up = Qt::Key_Up,
	.down = Qt::Key_Down,
	.tab = Qt::Key_Tab,
	.backtab = Qt::Key_Backtab,
	.backspace = Qt::Key_Backspace,
	.forwardDelete = Qt::Key_Delete,
	.home = Qt::Key_Home,
	.end = Qt::Key_End,
	.leftShift = Qt::Key_Shift,
	.rightShift = Qt::Key_Shift,
	.leftAlt = Qt::Key_Alt,
	.rightAlt = Qt::Key_AltGr,
	.pageUp = Qt::Key_PageUp,
	.pageDown = Qt::Key_PageDown,
	.f10 = Qt::Key_F10,
	.menu = Qt::Key_Menu,
	.firstLetter = Qt::Key_A,
	.shiftedLeft = Qt::Key_BraceLeft,
	.shiftedRight = Qt::Key_BraceRight,
};

namespace {

QApplication* application;
QThread* mainThread;
std::atomic<QAbstractEventDispatcher*> dispatcher{nullptr};
char failure[256];
QMutex queueLock;
WindowQueue pending;
BtrcShimEvent queue[TOOLKIT_EVENT_CAPACITY];
char* takenText;
unsigned int modifiers;
unsigned int nextWindowId = 1;
QList<BtrcShimWindow*> windows;
/* Counts what the display server delivered: input, focus and close requests. */
unsigned long arrivals;
/* Qt keeps the arguments it was started with for the life of the application. */
int argumentCount = 1;
char programName[] = "btrc";
char* arguments[] = {programName, nullptr};

int pop(void* data) {
	auto* out = static_cast<BtrcShimEvent*>(data);
	free(takenText);
	QMutexLocker locker(&queueLock);
	int slot = takeWindowEvent(&pending, &takenText);
	if (slot < 0) { return 0; }
	*out = queue[slot];
	out->text = takenText;
	return 1;
}

void pushPointer(BtrcShimWindow* window, unsigned int type, QPointF at, unsigned int button, int down, unsigned int clicks) {
	windowPointer(window, type, at.x(), at.y(), button, down, clicks);
}

/* Qt's buttons as the shim numbers them: X11's and GDK's numbers. */
unsigned int buttonOf(Qt::MouseButton button) {
	switch (button) {
	case Qt::LeftButton: return 1;
	case Qt::MiddleButton: return 2;
	case Qt::RightButton: return 3;
	case Qt::BackButton: return 8;
	case Qt::ForwardButton: return 9;
	default: return 0;
	}
}

void pushKey(BtrcShimWindow* window, QKeyEvent* key, int down) {
	modifiers = btrcQtModifiers(key->modifiers());
	pushWindowKey(window, &nativeKeys, key->key(), 0u, key->nativeScanCode(), down != 0, key->isAutoRepeat());
}

BtrcShimWindow* ownerOf(QWidget* widget) {
	auto* window = widget == nullptr ? nullptr : dynamic_cast<BtrcQtWindow*>(widget->window());
	return window == nullptr ? nullptr : window->owner;
}

/* Everything the application is sent, seen before any widget handles it.
 * This only observes: it counts arrivals and remembers where the pointer is
 * over each window's content, for the automation hooks. */
class Observer : public QObject {
protected:
	bool eventFilter(QObject* object, QEvent* event) override {
		switch (event->type()) {
		case QEvent::MouseMove:
		case QEvent::MouseButtonPress:
		case QEvent::MouseButtonRelease:
		case QEvent::MouseButtonDblClick:
		case QEvent::Enter: {
			arrivals++;
			auto* widget = qobject_cast<QWidget*>(object);
			BtrcShimWindow* window = ownerOf(widget);
			if (window == nullptr) { break; }
			QPointF at = event->type() == QEvent::Enter ? static_cast<QEnterEvent*>(event)->position() : static_cast<QMouseEvent*>(event)->position();
			QPointF local = window->content->mapFrom(widget->window(), widget->mapTo(widget->window(), at));
			window->pointerX = local.x();
			window->pointerY = local.y();
			window->pointerInside = QRectF(window->content->rect()).contains(local);
			break;
		}
		case QEvent::Leave: {
			arrivals++;
			auto* widget = qobject_cast<QWidget*>(object);
			BtrcShimWindow* window = ownerOf(widget);
			if (window != nullptr && widget == widget->window()) { window->pointerInside = false; }
			break;
		}
		case QEvent::Wheel:
		case QEvent::KeyPress:
		case QEvent::KeyRelease:
		case QEvent::InputMethod:
		case QEvent::FocusIn:
		case QEvent::FocusOut:
		case QEvent::WindowActivate:
		case QEvent::WindowDeactivate:
		case QEvent::Close: arrivals++; break;
		default: break;
		}
		return false;
	}
};

Observer* observer;

Clicks clicks;
QElapsedTimer sinceClick;

unsigned int countClick(unsigned int button, QPointF at) {
	auto* hints = QGuiApplication::styleHints();
	long long elapsed = sinceClick.isValid() ? sinceClick.elapsed() : -1;
	sinceClick.start();
	return nextClick(&clicks, button, at.x(), at.y(), elapsed, hints->mouseDoubleClickInterval(), hints->startDragDistance());
}

} // namespace

void btrcQtFail(const char* reason) { qstrncpy(failure, reason == nullptr ? "" : reason, sizeof failure); }

const QList<BtrcShimWindow*>& btrcQtWindows() { return windows; }

BtrcShimWindow* btrcQtWindowWithId(unsigned int id) {
	for (BtrcShimWindow* window : windows) {
		if (window->id == id) { return window; }
	}
	return nullptr;
}

/* When the queue is full the newest event is refused, never an older one
 * dropped. */
bool btrcQtPush(const BtrcShimEvent& event, const char* text) {
	char* copy = text == nullptr ? nullptr : strdup(text);
	int slot;
	{
		QMutexLocker locker(&queueLock);
		slot = reserveWindowEvent(&pending, copy);
		if (slot >= 0) {
			queue[slot] = event;
			queue[slot].text = nullptr;
		}
	}
	if (slot < 0) { free(copy); }
	if (QAbstractEventDispatcher* waiting = dispatcher.load()) { waiting->wakeUp(); }
	return slot >= 0;
}

void btrcQtPushWindow(BtrcShimWindow* window, unsigned int type) {
	pushWindow(window, type);
}

unsigned int btrcQtModifiers(Qt::KeyboardModifiers state) {
	return windowModifiers(state.testFlag(Qt::ShiftModifier), state.testFlag(Qt::ControlModifier),
		state.testFlag(Qt::AltModifier), state.testFlag(Qt::MetaModifier));
}

unsigned int btrcQtKey(int key) { return windowKey(&nativeKeys, (unsigned int)key); }

unsigned int btrcQtScancode(int key) { return windowScancode(&nativeKeys, (unsigned int)key); }

void btrcQtTurn() {
	QCoreApplication::sendPostedEvents();
	QCoreApplication::processEvents(QEventLoop::AllEvents);
	QThread::usleep(500);
}

/* The canvas: pointer input over the drawn content, and the input method
 * while BTRC's own editor has text input. */

BtrcQtCanvas::BtrcQtCanvas(BtrcShimWindow* window) : owner(window) {
	setMouseTracking(true);
	setFocusPolicy(Qt::ClickFocus);
	setAttribute(Qt::WA_InputMethodEnabled, false);
	setAutoFillBackground(false);
}

void BtrcQtCanvas::paintEvent(QPaintEvent* event) {
	if (owner->picture.isNull() && owner->child == nullptr) { return; }
	QPainter painter(this);
	painter.setCompositionMode(QPainter::CompositionMode_Source);
	/* Clear the old software picture or a control that moved off the GPU
	 * surface. The translucent window does not fill its own background. */
	if (owner->picture.isNull()) { painter.fillRect(event->rect(), Qt::transparent); }
	else { painter.drawImage(rect(), owner->picture); }
}

void BtrcQtCanvas::resizeEvent(QResizeEvent* event) {
	QWidget::resizeEvent(event);
	if (base != nullptr) { base->setGeometry(rect()); }
	resizeContent(owner, width(), height());
}

void BtrcQtCanvas::moveEvent(QMoveEvent* event) {
	QWidget::moveEvent(event);
	btrcQtPlaceSurface(owner);
}

void BtrcQtCanvas::mouseMoveEvent(QMouseEvent* event) {
	modifiers = btrcQtModifiers(event->modifiers());
	pushPointer(owner, BTRC_SHIM_EVENT_MOUSE_MOTION, event->position(), 0, 0, 0);
}

void BtrcQtCanvas::mousePressEvent(QMouseEvent* event) {
	modifiers = btrcQtModifiers(event->modifiers());
	setFocus(Qt::MouseFocusReason);
	unsigned int button = buttonOf(event->button());
	pushPointer(owner, BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN, event->position(), button, 1, countClick(button, event->position()));
}

void BtrcQtCanvas::mouseDoubleClickEvent(QMouseEvent* event) { mousePressEvent(event); }

void BtrcQtCanvas::mouseReleaseEvent(QMouseEvent* event) {
	modifiers = btrcQtModifiers(event->modifiers());
	pushPointer(owner, BTRC_SHIM_EVENT_MOUSE_BUTTON_UP, event->position(), buttonOf(event->button()), 0, clicks.count);
}

static void setMomentumClock(BtrcShimWindow* window, bool active) {
	if (!active) {
		if (window->kineticClock != nullptr) { window->kineticClock->stop(); }
		return;
	}
	if (window->kineticClock == nullptr) {
		window->kineticClock = new QTimer(window->window);
		window->kineticClock->setTimerType(Qt::PreciseTimer);
		QObject::connect(window->kineticClock, &QTimer::timeout, window->window, [window] { stepMomentum(window, &window->kinetic); });
	}
	window->kineticClock->start(frameMilliseconds(btrcShimWindowRefreshRateMillihertz(window)));
}

void BtrcQtCanvas::wheelEvent(QWheelEvent* event) {
	modifiers = btrcQtModifiers(event->modifiers());
	owner->pointerX = event->position().x();
	owner->pointerY = event->position().y();
	int phase = SCROLL_NONE;
	switch (event->phase()) {
	case Qt::ScrollBegin: phase = SCROLL_BEGAN; break;
	case Qt::ScrollUpdate: phase = SCROLL_CHANGED; break;
	case Qt::ScrollEnd: phase = SCROLL_ENDED; break;
	case Qt::ScrollMomentum: phase = SCROLL_MOMENTUM; break;
	default: break;
	}
	QPoint pixels = event->pixelDelta();
	QPoint angles = event->angleDelta();
	scrollWindow(owner, &owner->kinetic, phase, pixels.x(), pixels.y(), angles.x(), angles.y());
	event->accept();
}

void BtrcQtCanvas::enterEvent(QEnterEvent* event) {
	btrcQtPushWindow(owner, BTRC_SHIM_EVENT_WINDOW_MOUSE_ENTER);
	pushPointer(owner, BTRC_SHIM_EVENT_MOUSE_MOTION, event->position(), 0, 0, 0);
}

void BtrcQtCanvas::leaveEvent(QEvent* event) {
	(void)event;
	btrcQtPushWindow(owner, BTRC_SHIM_EVENT_WINDOW_MOUSE_LEAVE);
}

/* What the input method composes arrives as editing, and what it commits
 * as text. */
void BtrcQtCanvas::inputMethodEvent(QInputMethodEvent* event) {
	if (!event->commitString().isEmpty()) {
		pushWindowText(owner, event->commitString().toUtf8().constData(), false, 0);
	}
	int cursor = (int)event->preeditString().size();
	for (const QInputMethodEvent::Attribute& attribute : event->attributes()) {
		if (attribute.type == QInputMethodEvent::Cursor) { cursor = attribute.start; }
	}
	pushWindowText(owner, event->preeditString().toUtf8().constData(), true, (int)event->preeditString().left(cursor).toUtf8().size());
	event->accept();
}

QVariant BtrcQtCanvas::inputMethodQuery(Qt::InputMethodQuery query) const {
	switch (query) {
	case Qt::ImEnabled: return owner->textInput;
	case Qt::ImCursorRectangle: return QVariant(QRectF(owner->inputArea));
	case Qt::ImHints: return (int)Qt::ImhNone;
	default: return QWidget::inputMethodQuery(query);
	}
}

static void nativeGesture(BtrcShimWindow* window, QNativeGestureEvent* event) {
	modifiers = btrcQtModifiers(event->modifiers());
	switch (event->gestureType()) {
	case Qt::BeginNativeGesture:
		startGesture(window, event->fingerCount(), event->position().x(), event->position().y());
		break;
	case Qt::PanNativeGesture:
		panGesture(window, event->delta().x(), event->delta().y());
		break;
	case Qt::ZoomNativeGesture:
	case Qt::RotateNativeGesture:
		transformGesture(window, event->gestureType() == Qt::ZoomNativeGesture, event->value());
		break;
	case Qt::EndNativeGesture:
		endGesture(window);
		break;
	default: break;
	}
}

bool BtrcQtCanvas::event(QEvent* event) {
	if (event->type() == QEvent::NativeGesture) {
		nativeGesture(owner, static_cast<QNativeGestureEvent*>(event));
		event->accept();
		return true;
	}
	if (event->type() == QEvent::DevicePixelRatioChange) {
		windowScaleChanged(owner);
	}
	return QWidget::event(event);
}

/* The window. */

BtrcQtWindow::BtrcQtWindow(BtrcShimWindow* window) : owner(window) {
	/* Where no control covers it the window is clear: the drawn content lies
	 * on a surface below it. */
	setAttribute(Qt::WA_TranslucentBackground);
	setAutoFillBackground(false);
	window->content = new BtrcQtCanvas(window);
	setCentralWidget(window->content);
	window->frameClock = new QTimer(this);
	window->frameClock->setTimerType(Qt::PreciseTimer);
	QObject::connect(window->frameClock, &QTimer::timeout, this, [window] { btrcQtDisplayFrame(window); });
}

void BtrcQtWindow::closeEvent(QCloseEvent* event) {
	event->ignore();
	btrcQtPushWindow(owner, BTRC_SHIM_EVENT_WINDOW_CLOSE_REQUESTED);
}

/* Every key the controls leave is queued as a key and then, when it types
 * something and no input method took it, as text. */
void BtrcQtWindow::keyPressEvent(QKeyEvent* event) {
	pushKey(owner, event, 1);
	QString text = event->text();
	bool chord = (event->modifiers() & (Qt::ControlModifier | Qt::AltModifier | Qt::MetaModifier)) != 0;
	if (!text.isEmpty() && keyTypesText(text.at(0).unicode(), chord)) {
		pushWindowText(owner, text.toUtf8().constData(), false, 0);
	}
	event->accept();
}

void BtrcQtWindow::keyReleaseEvent(QKeyEvent* event) {
	pushKey(owner, event, 0);
	event->accept();
}

void BtrcQtWindow::changeEvent(QEvent* event) {
	QMainWindow::changeEvent(event);
	if (event->type() == QEvent::ActivationChange) {
		qtActivation(owner, isActiveWindow(), isVisible());
	} else if (event->type() == QEvent::WindowStateChange) {
		windowStateChanged(owner, windowState().testFlag(Qt::WindowMinimized), windowState().testFlag(Qt::WindowFullScreen), false);
	}
}

void BtrcQtWindow::showEvent(QShowEvent* event) {
	QMainWindow::showEvent(event);
	qtVisibility(owner, true, event->spontaneous());
}

void BtrcQtWindow::hideEvent(QHideEvent* event) {
	QMainWindow::hideEvent(event);
	qtVisibility(owner, false, event->spontaneous());
}

/* A window that comes back from hiding has a new surface of its own on
 * Wayland, which the GPU surface follows. */
bool BtrcQtWindow::event(QEvent* event) {
	bool handled = QMainWindow::event(event);
	if (event->type() == QEvent::Show || event->type() == QEvent::WinIdChange || event->type() == QEvent::UpdateRequest) { btrcQtPlaceSurface(owner); }
	return handled;
}

/* The shim's functions. */

bool btrcShimInit(void) {
	if (application != nullptr) { return true; }
	/* Qt reads the platform from the session type, which a compositor started
	 * for one program does not set: a compositor's socket names it. */
	const char* wayland = getenv("WAYLAND_DISPLAY");
	if (getenv("QT_QPA_PLATFORM") == nullptr && wayland != nullptr && wayland[0] != '\0') { setenv("QT_QPA_PLATFORM", "wayland;xcb", 0); }
	application = new QApplication(argumentCount, arguments);
	QGuiApplication::setQuitOnLastWindowClosed(false);
	mainThread = QThread::currentThread();
	dispatcher.store(QCoreApplication::eventDispatcher());
	observer = new Observer;
	application->installEventFilter(observer);
	return true;
}

const char* btrcShimError(void) { return failure; }

/* Qt follows the desktop's colour scheme; a program that asks for one sets
 * it for the whole application. Where no platform theme answers that with
 * a palette of the same scheme, as with Fusion and no desktop theme, the
 * module gives the application one, so labels, menus and fields follow. */
namespace {

QPalette darkPalette() {
	QPalette palette;
	auto set = [&](QPalette::ColorRole role, QColor active, QColor disabled) {
		palette.setColor(QPalette::Active, role, active);
		palette.setColor(QPalette::Inactive, role, active);
		palette.setColor(QPalette::Disabled, role, disabled);
	};
	QColor text(236, 236, 236);
	QColor dimmed(127, 127, 127);
	set(QPalette::Window, QColor(45, 45, 45), QColor(45, 45, 45));
	set(QPalette::WindowText, text, dimmed);
	set(QPalette::Base, QColor(30, 30, 30), QColor(37, 37, 37));
	set(QPalette::AlternateBase, QColor(40, 40, 40), QColor(40, 40, 40));
	set(QPalette::ToolTipBase, QColor(60, 60, 60), QColor(60, 60, 60));
	set(QPalette::ToolTipText, text, dimmed);
	set(QPalette::PlaceholderText, QColor(140, 140, 140), dimmed);
	set(QPalette::Text, text, dimmed);
	set(QPalette::Button, QColor(53, 53, 53), QColor(48, 48, 48));
	set(QPalette::ButtonText, text, dimmed);
	set(QPalette::BrightText, QColor(255, 85, 85), QColor(255, 85, 85));
	set(QPalette::Light, QColor(74, 74, 74), QColor(74, 74, 74));
	set(QPalette::Midlight, QColor(62, 62, 62), QColor(62, 62, 62));
	set(QPalette::Mid, QColor(42, 42, 42), QColor(42, 42, 42));
	set(QPalette::Dark, QColor(31, 31, 31), QColor(31, 31, 31));
	set(QPalette::Shadow, QColor(0, 0, 0), QColor(0, 0, 0));
	set(QPalette::Highlight, QColor(61, 127, 217), QColor(70, 70, 70));
	set(QPalette::HighlightedText, QColor(255, 255, 255), dimmed);
	set(QPalette::Link, QColor(111, 168, 255), dimmed);
	set(QPalette::LinkVisited, QColor(181, 140, 255), dimmed);
	return palette;
}

/* The palette the application had before the module gave it one. */
bool paletteGiven = false;
QPalette paletteBefore;

bool looksDark(const QPalette& palette) { return palette.color(QPalette::Window).lightness() < 128; }

void matchPalette(bool dark) {
	QPalette current = QApplication::palette();
	if (looksDark(current) == dark) { return; }
	if (!paletteGiven) {
		paletteBefore = current;
		paletteGiven = true;
	}
	QApplication::setPalette(dark ? darkPalette() : (looksDark(paletteBefore) ? QApplication::style()->standardPalette() : paletteBefore));
}

void restorePalette() {
	if (!paletteGiven) { return; }
	paletteGiven = false;
	QApplication::setPalette(paletteBefore);
}

} // namespace

void btrcShimSetDarkAppearance(bool dark) {
	if (application == nullptr) { return; }
	QGuiApplication::styleHints()->setColorScheme(dark ? Qt::ColorScheme::Dark : Qt::ColorScheme::Light);
	matchPalette(dark);
}

void btrcShimWindowSetDarkAppearance(BtrcShimWindow* window, bool dark) {
	(void)window;
	btrcShimSetDarkAppearance(dark);
}

void btrcShimWindowInheritAppearance(BtrcShimWindow* window) {
	(void)window;
	if (application == nullptr) { return; }
	QGuiApplication::styleHints()->unsetColorScheme();
	restorePalette();
}

void btrcShimSetLiveResizeCallback(BtrcShimLiveResizeFn callback) { liveResize = callback; }

bool btrcShimIsMainThread(void) { return mainThread == nullptr || QThread::currentThread() == mainThread; }

unsigned long long btrcShimTicksNS(void) {
	struct timespec now;
	clock_gettime(CLOCK_MONOTONIC, &now);
	return (unsigned long long)now.tv_sec * 1000000000ULL + (unsigned long long)now.tv_nsec;
}

BtrcShimWindow* btrcShimWindowCreate(const char* title, int width, int height) {
	auto* window = new BtrcShimWindow;
	window->id = nextWindowId++;
	window->window = new BtrcQtWindow(window);
	window->window->setWindowTitle(QString::fromUtf8(title));
	windows.append(window);
	btrcQtAttachMenuBar(window);
	btrcShimWindowSetSize(window, width, height);
	window->width = width;
	window->height = height;
	btrcQtModesCreate(window);
	return window;
}

void btrcShimWindowDestroy(BtrcShimWindow* window) {
	if (window == nullptr) { return; }
	windows.removeAll(window);
	btrcQtForgetWindowMenus(window);
	window->frames = false;
	/* Controls still in the window leave it first: none keeps a pointer to it. */
	btrcShimWindowBeginPlacement(window);
	btrcShimWindowEndPlacement(window);
	btrcQtDestroySurface(window);
	btrcWaylandModesFree(window->modes);
	delete window->window;
	delete window;
}

bool btrcShimWindowShow(BtrcShimWindow* window) {
	window->window->show();
	window->window->raise();
	window->window->activateWindow();
	return true;
}

/* A sheet is a window-modal dialog of its parent, kept above it. */
bool btrcShimWindowPresentSheet(BtrcShimWindow* window, BtrcShimWindow* parent) {
	if (parent != nullptr && !window->window->isVisible()) {
		window->window->setParent(parent->window, Qt::Dialog);
		window->window->setWindowModality(Qt::WindowModal);
	}
	return btrcShimWindowShow(window);
}

bool btrcShimWindowHide(BtrcShimWindow* window) {
	window->window->hide();
	return true;
}

bool btrcShimWindowIsHidden(BtrcShimWindow* window) { return !window->window->isVisible(); }

void btrcShimWindowSetTitle(BtrcShimWindow* window, const char* title) { window->window->setWindowTitle(QString::fromUtf8(title)); }

/* The size asked for is the content's; the window adds its menu bar. */
void btrcShimWindowSetSize(BtrcShimWindow* window, int width, int height) {
	QWidget* bar = window->window->menuWidget();
	int extra = bar == nullptr ? 0 : bar->sizeHint().height();
	window->width = width;
	window->height = height;
	window->content->resize(width, height);
	window->window->resize(width, height + extra);
}

void btrcShimWindowSetMinimumSize(BtrcShimWindow* window, int width, int height) { window->content->setMinimumSize(qMax(0, width), qMax(0, height)); }

double btrcShimWindowPixelDensity(BtrcShimWindow* window) { return window->window->devicePixelRatioF(); }

int btrcShimWindowRefreshRateMillihertz(BtrcShimWindow* window) {
	QScreen* screen = window->window->screen();
	double rate = screen == nullptr ? 0.0 : screen->refreshRate();
	return refreshMillihertz(rate);
}

/* The screen's place in the application's list, from one. */
long long btrcShimWindowDisplayId(BtrcShimWindow* window) {
	QScreen* screen = window->window->screen();
	qsizetype index = QGuiApplication::screens().indexOf(screen);
	return index < 0 ? 0 : (long long)index + 1;
}

void btrcQtLinkDisplay(BtrcShimWindow* window) {
	WindowTiming timing = windowTiming(window, window->frames, window->presents != nullptr);
	__atomic_store_n(&window->frameRate, timing.rate, __ATOMIC_RELAXED);
	__atomic_store(&window->frameDensity, &timing.density, __ATOMIC_RELAXED);
	if (timing.toolkitClock) { window->frameClock->start(frameMilliseconds(timing.rate)); }
	else { window->frameClock->stop(); }
	btrcWaylandFramesSetPeriod(window->presents, timing.period);
}

void btrcShimWindowSetDisplayFrameActive(BtrcShimWindow* window, bool active) {
	if (window != nullptr) { setDisplayActive(window, &window->frames, active); }
}

static Qt::CursorShape cursorShape(int cursor) {
	switch (cursor) {
	case BTRC_SHIM_CURSOR_TEXT: return Qt::IBeamCursor;
	case BTRC_SHIM_CURSOR_POINTER: return Qt::PointingHandCursor;
	case BTRC_SHIM_CURSOR_CROSSHAIR: return Qt::CrossCursor;
	case BTRC_SHIM_CURSOR_RESIZE_EW: return Qt::SizeHorCursor;
	case BTRC_SHIM_CURSOR_RESIZE_NS: return Qt::SizeVerCursor;
	case BTRC_SHIM_CURSOR_OPEN_HAND: return Qt::OpenHandCursor;
	case BTRC_SHIM_CURSOR_CLOSED_HAND: return Qt::ClosedHandCursor;
	case BTRC_SHIM_CURSOR_RESIZE_NWSE: return Qt::SizeFDiagCursor;
	case BTRC_SHIM_CURSOR_RESIZE_NESW: return Qt::SizeBDiagCursor;
	case BTRC_SHIM_CURSOR_COPY: return Qt::DragCopyCursor;
	case BTRC_SHIM_CURSOR_MOVE: return Qt::SizeAllCursor;
	case BTRC_SHIM_CURSOR_NOT_ALLOWED: return Qt::ForbiddenCursor;
	case BTRC_SHIM_CURSOR_NONE: return Qt::BlankCursor;
	default: return Qt::ArrowCursor;
	}
}

/* The program's cursor, unless the pointer is held: then it waits. */
static void showCursor(BtrcShimWindow* window, const QCursor& cursor) {
	if (window->pointerHidden) { window->heldCursor = cursor; }
	else { window->content->setCursor(cursor); }
}

void btrcShimWindowSetCursor(BtrcShimWindow* window, int cursor) { showCursor(window, QCursor(cursorShape(cursor))); }

/* A picture cursor is drawn at its size in points: its pixmap carries the
 * image's pixels per point, and its hot spot is in points. */
static void nativePixelCursor(BtrcShimWindow* window, const unsigned char* rgba, int width, int height, int hotX, int hotY, double scale) {
	CursorMetrics metrics;
	cursorMetrics(&metrics, width, height, hotX, hotY, scale);
	QPixmap pixmap = QPixmap::fromImage(btrcQtImage(rgba, width, height));
	pixmap.setDevicePixelRatio(metrics.scale);
	showCursor(window, QCursor(pixmap, metrics.hotX, metrics.hotY));
}

/* Qt Widgets offers neither a pointer lock nor the Wayland keyboard
 * shortcuts inhibitor to its applications: on Wayland the window asks the
 * compositor itself, on Qt's connection (Wayland.cpp). */
bool btrcShimWindowSupportsMode(BtrcShimWindow* window, int mode) {
	return supportsWindowMode(window, mode, false);
}

void btrcShimWindowRequestMode(BtrcShimWindow* window, int mode, bool on) {
	requestWindowMode(window, mode, on);
}

bool btrcShimWindowModeActive(BtrcShimWindow* window, int mode) {
	return activeWindowMode(window, mode, false);
}

/* Wayland places the GPU surface below the window. X11 cannot, so there the
 * GPU's frames reach the screen as pictures under the controls. */
bool btrcShimWindowShowsPictures(BtrcShimWindow* window) {
	(void)window;
	return QGuiApplication::platformName() != QLatin1String("wayland");
}

void btrcShimWindowShowPicture(BtrcShimWindow* window, const unsigned char* pixels, int pixelWidth, int pixelHeight) {
	window->picture = btrcQtImage(pixels, pixelWidth, pixelHeight);
	window->content->update();
}

/* While text is being entered the input method is told so: it may then
 * compose, and show what it composes beside the text input area. */
static void nativeTextInput(BtrcShimWindow* window, bool enabled) {
	window->content->setAttribute(Qt::WA_InputMethodEnabled, enabled);
	if (window->content->hasFocus()) {
		Qt::InputMethodQueries queries = Qt::ImEnabled;
		if (enabled) { queries |= Qt::ImCursorRectangle; }
		QGuiApplication::inputMethod()->update(queries);
	}
}

void btrcShimWindowClearComposition(BtrcShimWindow* window) {
	if (window->content->hasFocus()) { QGuiApplication::inputMethod()->reset(); }
}

void btrcShimWindowSetTextInputArea(BtrcShimWindow* window, int x, int y, int width, int height) {
	window->inputArea = QRect(x, y, width, height);
	if (window->content->hasFocus()) { QGuiApplication::inputMethod()->update(Qt::ImCursorRectangle); }
}

unsigned int btrcShimModState(void) { return modifiers; }

/* Touchscreens reach Qt's widgets as Qt's own gestures; BTRC's drawn views
 * get a touch as the pointer events Qt makes of it. */
const char* btrcShimTouchLimitation(void) { return "the Qt toolkit gives drawn views a touchscreen's touches as pointer events"; }

/* Text is laid out by Qt in the desktop's font and drawn as coverage; the
 * picture is that coverage as white's alpha. A 72 dpi image makes a point
 * one pixel. */
unsigned char* btrcShimRasterizeText(const char* text, double pixelSize, bool bold, int lineHeight, int* width, int* height) {
	if (!validTextRun(text, pixelSize, width, height)) {
		btrcQtFail("invalid text run");
		return nullptr;
	}
	QImage probe(1, 1, QImage::Format_ARGB32_Premultiplied);
	probe.setDotsPerMeterX(2835);
	probe.setDotsPerMeterY(2835);
	QFont font = QFontDatabase::systemFont(QFontDatabase::GeneralFont);
	font.setPointSizeF(pixelSize);
	font.setBold(bold);
	QString run = QString::fromUtf8(text);
	QFontMetricsF metrics(font, &probe);
	QRectF ink = metrics.boundingRect(run);
	TextBounds bounds;
	if (!measureTextRun(&bounds, ink.left(), ink.right(), ink.top(), ink.bottom(), metrics.horizontalAdvance(run), -metrics.ascent(), metrics.descent(), lineHeight, false)) {
		btrcQtFail("the text run cannot be drawn");
		return nullptr;
	}
	QImage image(bounds.width, bounds.height, QImage::Format_ARGB32_Premultiplied);
	if (image.isNull()) { return nullptr; }
	image.setDotsPerMeterX(2835);
	image.setDotsPerMeterY(2835);
	image.fill(Qt::transparent);
	{
		QPainter painter(&image);
		painter.setFont(font);
		painter.setPen(Qt::white);
		painter.drawText(QPointF(bounds.x, bounds.y), run);
	}
	return textRunMask(&bounds, nullptr, reinterpret_cast<const uint32_t*>(image.constBits()),
	                   (size_t)image.bytesPerLine() / sizeof(uint32_t), width, height);
}

bool btrcShimSetClipboardText(const char* text) {
	if (application == nullptr || text == nullptr) { return false; }
	QGuiApplication::clipboard()->setText(QString::fromUtf8(text));
	return true;
}

bool btrcShimHasClipboardText(void) { return application != nullptr && !QGuiApplication::clipboard()->text().isNull() && !QGuiApplication::clipboard()->text().isEmpty(); }

char* btrcShimGetClipboardText(void) {
	if (application == nullptr) { return nullptr; }
	QString text = QGuiApplication::clipboard()->text();
	return text.isNull() ? nullptr : strdup(text.toUtf8().constData());
}

int btrcShimPollEvent(BtrcShimEvent* out) {
	QCoreApplication::sendPostedEvents();
	QCoreApplication::processEvents(QEventLoop::AllEvents);
	(void)btrcQtRunPollers();
	return pop(out);
}

bool btrcShimApplicationActivate(void) {
	bool activated = false;
	for (BtrcShimWindow* window : windows) {
		if (window != nullptr && window->window != nullptr && window->window->isVisible()) {
			window->window->raise();
			window->window->activateWindow();
			activated = true;
		}
	}
	return activated;
}

unsigned int btrcShimWindowNamed(const char* title) {
	if (title == nullptr) { return 0; }
	QString wanted = QString::fromUtf8(title);
	for (BtrcShimWindow* window : windows) {
		if (window->window->windowTitle() == wanted) { return window->id; }
	}
	return 0;
}

int btrcShimAutomationDisplay(void) {
	QString platform = QGuiApplication::platformName();
	if (platform == QLatin1String("wayland")) { return BTRC_SHIM_DISPLAY_WAYLAND; }
	if (platform == QLatin1String("xcb")) { return BTRC_SHIM_DISPLAY_X11; }
	return BTRC_SHIM_DISPLAY_NONE;
}

unsigned long btrcShimAutomationSerial(void) { return arrivals; }

int btrcShimAutomationAwait(unsigned long serial, int timeoutMilliseconds) {
	return awaitWindowInput(&arrivals, serial, timeoutMilliseconds, timeoutMilliseconds == -1);
}

int btrcShimAutomationWindows(void) { return (int)windows.size(); }

int btrcShimAutomationTextFocused(unsigned int window) {
	BtrcShimWindow* candidate = btrcQtWindowWithId(window);
	QWidget* focus = QApplication::focusWidget();
	if (candidate == nullptr || focus == nullptr || focus->window() != candidate->window) { return 0; }
	return qobject_cast<QLineEdit*>(focus) != nullptr || qobject_cast<QTextEdit*>(focus) != nullptr || qobject_cast<QPlainTextEdit*>(focus) != nullptr || qobject_cast<QAbstractSpinBox*>(focus) != nullptr ? 1 : 0;
}

static bool nativeClickButton(BtrcShimWindow* window, double x, double y) {
	if (!QRectF(window->content->rect()).contains(x, y)) { return false; }
	QWidget* hit = window->content->childAt((int)x, (int)y);
	for (; hit != nullptr && hit != window->content; hit = hit->parentWidget()) {
		if (auto* target = qobject_cast<QAbstractButton*>(hit)) {
			target->click();
			return true;
		}
	}
	return false;
}

static unsigned char* nativeCopyPicture(BtrcShimWindow* window, int width, int height) {
	if (window->child != nullptr && window->picture.isNull()) { return nullptr; }
	QImage shown = window->picture.convertToFormat(QImage::Format_RGBA8888);
	return copyWindowPicture(shown.constBits(), shown.width(), shown.height(), (size_t)shown.bytesPerLine(), width, height);
}

void btrcQtDisplayFrame(BtrcShimWindow* window) {
	unsigned long long now = btrcShimTicksNS();
	int rate = __atomic_load_n(&window->frameRate, __ATOMIC_RELAXED);
	double density = 1.0;
	__atomic_load(&window->frameDensity, &density, __ATOMIC_RELAXED);
	unsigned long long sequence = __atomic_add_fetch(&window->frameSequence, 1ULL, __ATOMIC_RELAXED);
	btrcWaylandFramesWatch(window->presents);
	pushDisplayFrame(window, now, rate, density, sequence);
}
