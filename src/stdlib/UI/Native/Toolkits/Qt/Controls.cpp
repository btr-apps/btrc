/* btrc-native-justification: abi — Qt is C++: its classes, slots and signal connections cannot cross the opaque C++ owner projection, which has no callbacks, and [[native.toolkits]] builds only native sources. */
/* The Qt toolkit's native controls (ShimControls.h) and where they sit.
 *
 * Each control is a Qt widget inside a slot: the slot is a child of the
 * window's canvas with the visible part of the control's frame, so Qt clips
 * the control to what its ancestors show, and the control keeps its whole
 * frame inside it. A hole placed after a slot is cut out of the slot's
 * mask, so the drawn content below the window shows through. Qt's style
 * draws every control; only colours BTRC chooses reach a palette. */
#include "Qt.h"
#include <QtCore/QTimer>
#include <QtGui/QFontMetrics>
#include <QtGui/QKeyEvent>
#include <QtGui/QPainter>
#include <QtGui/QPainterPath>
#include <QtGui/QStandardItemModel>
#include <QtWidgets/QAbstractItemView>
#include <QtWidgets/QApplication>
#include <QtWidgets/QButtonGroup>
#include <QtWidgets/QCheckBox>
#include <QtWidgets/QComboBox>
#include <QtWidgets/QHBoxLayout>
#include <QtWidgets/QLabel>
#include <QtWidgets/QLineEdit>
#include <QtWidgets/QProgressBar>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QScrollBar>
#include <QtWidgets/QSlider>
#include <QtWidgets/QStyleOption>
#include <QtWidgets/QStylePainter>
#include <QtWidgets/QVBoxLayout>
#include <math.h>

#include "../ToolkitPicture.generated.h"

struct SymbolCanvas {
	QPainter& painter;
	QColor ink;

	void paint(const QPainterPath& path, double stroke) const {
		if (stroke > 0.0) { painter.strokePath(path, QPen(ink, stroke, Qt::SolidLine, Qt::RoundCap, Qt::RoundJoin)); }
		else { painter.fillPath(path, ink); }
	}
};

static void drawLine(SymbolCanvas* canvas, double x, double y, double endX, double endY, double stroke) {
	QPainterPath path;
	path.moveTo(x, y);
	path.lineTo(endX, endY);
	canvas->paint(path, stroke);
}

static void drawTriangle(SymbolCanvas* canvas, double x, double y, double secondX, double secondY, double thirdX, double thirdY) {
	QPainterPath path;
	path.moveTo(x, y);
	path.lineTo(secondX, secondY);
	path.lineTo(thirdX, thirdY);
	path.closeSubpath();
	canvas->paint(path, 0.0);
}

static void drawRectangle(SymbolCanvas* canvas, double x, double y, double width, double height, double radius, double stroke) {
	QPainterPath path;
	path.addRoundedRect(QRectF(x, y, width, height), radius, radius);
	canvas->paint(path, stroke);
}

static void drawCircle(SymbolCanvas* canvas, double x, double y, double radius, double stroke) {
	QPainterPath path;
	path.addEllipse(QPointF(x, y), radius, radius);
	canvas->paint(path, stroke);
}

struct SymbolShape;
static void appendControlShape(BtrcShimControl* button, const SymbolShape* shape);

#include "QtControlsPolicy.generated.h"

struct BtrcShimControl {
	unsigned int id = 0;
	QWidget* widget = nullptr;
	QWidget* slot = nullptr;
	/* Where BTRC put the widget in its slot. */
	QRect frame;
	BtrcShimWindow* window = nullptr;
	void (*release)(void* state) = nullptr;
	void* state = nullptr;
	int disabled = 0;
	bool wantsFocus = false;
	/* A button. */
	bool selected = false;
	bool transparent = false;
	double symbolSize = 0.0;
	QList<SymbolShape> shapes;
	/* A select. */
	QString shown;
	int marked = -1;
	int popupState = SELECT_CLOSED;
	/* A slider. */
	Slider slider = {0.0, 1.0, 0, 0, 0};
	/* A level. */
	double warning = 1.0;
	double critical = 1.0;
	/* A picture and a fill. */
	QImage picture;
	PictureCrop crop = {};
	QColor fill;
	QColor border;
	double radius = 0.0;
	double borderWidth = 0.0;
	/* A scroll bar. */
	bool vertical = false;
	/* A part of a composite view, which BTRC never places. */
	bool part = false;
	/* A segmented control's exclusive button group. */
	QButtonGroup* segmentedGroup = nullptr;
};

namespace {

class Slot : public QWidget {
public:
	explicit Slot(BtrcShimControl* owner) : control(owner) { setAttribute(Qt::WA_NoSystemBackground); }
	BtrcShimControl* control;
	/* Membership in the current pass avoids searching the new list for
	 * every slot in the previous one when stacking order changes. */
	const BtrcQtPlacement* pending = nullptr;
};

/* Some widgets size themselves when their content changes (a combo box
 * that fits its items): BTRC's frame wins. */
class Keeper : public QObject {
public:
	explicit Keeper(BtrcShimControl* owner) : QObject(owner->widget), control(owner) {}
	BtrcShimControl* control;

protected:
	bool eventFilter(QObject* object, QEvent* event) override {
		if ((event->type() == QEvent::Resize || event->type() == QEvent::Move) && control->frame.isValid()) {
			auto* widget = static_cast<QWidget*>(object);
			if (widget->geometry() != control->frame) { widget->setGeometry(control->frame); }
		}
		return false;
	}
};

void push(BtrcShimControl* control, unsigned int type, int data = 0) { btrcQtControlPush(control, type, data); }

/* Reports a control gaining and losing the keyboard, and Escape. */
class Watcher : public QObject {
public:
	Watcher(BtrcShimControl* owner, QObject* parent, bool reportsFocus = true) : QObject(parent), control(owner), focus(reportsFocus) {}
	BtrcShimControl* control;
	bool focus;
	/* What was last reported. */
	bool focused = false;
	void (*escape)(BtrcShimControl* control) = nullptr;

protected:
	bool eventFilter(QObject* object, QEvent* event) override {
		(void)object;
		if (focus && (event->type() == QEvent::FocusIn || event->type() == QEvent::FocusOut)) {
			bool entered = event->type() == QEvent::FocusIn;
			unsigned int type = focusTransition(&focused, entered, !entered && QApplication::activePopupWidget() != nullptr);
			if (type != 0) { push(control, type); }
		} else if (event->type() == QEvent::KeyPress && escape != nullptr && static_cast<QKeyEvent*>(event)->key() == Qt::Key_Escape) {
			escape(control);
			return true;
		}
		return false;
	}
};

Watcher* watch(BtrcShimControl* control) {
	auto* watcher = new Watcher(control, control->widget);
	control->widget->installEventFilter(watcher);
	return watcher;
}

QColor colorOf(int red, int green, int blue, int alpha) { return QColor(colorChannel(red), colorChannel(green), colorChannel(blue), colorChannel(alpha)); }

/* Recolour one role of a widget's palette, or give the role back to the style. */
void recolor(QWidget* widget, QPalette::ColorRole role, bool custom, QColor color) {
	QPalette palette = widget->palette();
	if (custom) { palette.setColor(role, color); }
	else { palette.setColor(role, QApplication::palette(widget).color(role)); }
	widget->setPalette(palette);
}

QRect slotRect(SlotBounds area) { return QRect(area.x, area.y, area.width, area.height); }

/* A button that draws nothing while it is transparent, and keeps the state
 * BTRC gives it however it is clicked. */
class Button : public QPushButton {
public:
	explicit Button(BtrcShimControl* owner) : control(owner) {}
	BtrcShimControl* control;

	/* Qt's styles give a titled button a least width, and a symbol beside a
	 * short title would fit inside it: the symbol's room comes on top of the
	 * title's, so a symbol always widens the button. */
	QSize sizeHint() const override {
		QSize hint = QPushButton::sizeHint();
		if (icon().isNull() || text().isEmpty()) { return hint; }
		QStyleOptionButton option;
		initStyleOption(&option);
		option.icon = QIcon();
		option.iconSize = QSize();
		QSize title = style()->sizeFromContents(QStyle::CT_PushButton, &option, fontMetrics().size(Qt::TextShowMnemonic, text()), this);
		return QSize(buttonWidth(hint.width(), title.width(), iconSize().width()), hint.height());
	}

protected:
	void paintEvent(QPaintEvent* event) override {
		if (!control->transparent) { QPushButton::paintEvent(event); }
	}
	void changeEvent(QEvent* event) override {
		QPushButton::changeEvent(event);
		if (event->type() == QEvent::PaletteChange || event->type() == QEvent::StyleChange) { refreshSymbol(); }
	}

public:
	/* The symbol is drawn in the text's colour at the screen's pixels. */
	void refreshSymbol() {
		if (control == nullptr) { return; }
		if (control->symbolSize <= 0.0) {
			setIcon(QIcon());
			return;
		}
		double scale = devicePixelRatioF();
		int side = symbolPixels(control->symbolSize, scale);
		QPixmap pixmap(side, side);
		pixmap.fill(Qt::transparent);
		{
			QPainter painter(&pixmap);
			painter.setRenderHint(QPainter::Antialiasing);
			painter.scale(scale, scale);
			SymbolCanvas canvas{painter, palette().color(QPalette::ButtonText)};
			drawSymbol(&canvas, {control->shapes.constData(), (size_t)control->shapes.size()});
		}
		pixmap.setDevicePixelRatio(scale);
		setIcon(QIcon(pixmap));
		int points = symbolPixels(control->symbolSize, 1.0);
		setIconSize(QSize(points, points));
	}
};

/* A select shows the text BTRC gives it, which need not be one of its
 * items, and never changes what it shows itself. */
class Select : public QComboBox {
public:
	explicit Select(BtrcShimControl* owner) : control(owner) {}
	BtrcShimControl* control;
	bool pressed = false;

	void showPopup() override {
		control->popupState = SELECT_OPEN;
		push(control, BTRC_SHIM_EVENT_CONTROL_SELECT_OPENED);
		QComboBox::showPopup();
	}

	/* Qt closes the list before it reports the choice: the dismissal waits
	 * for the loop's next turn, so a choice comes first. */
	void hidePopup() override {
		QComboBox::hidePopup();
		int escaped = dismissSelection(&control->popupState);
		if (escaped < 0) { return; }
		QPointer<Select> self(this);
		QTimer::singleShot(0, this, [self, escaped] {
			if (self != nullptr) { push(self->control, BTRC_SHIM_EVENT_CONTROL_SELECT_DISMISSED, escaped); }
		});
	}

protected:
	/* The list opens on a click, as GTK's and the web's do: Qt's own opens
	 * on the press and closes again when a held button comes up outside the
	 * list, which a press that only lingers would do. */
	void mousePressEvent(QMouseEvent* event) override {
		if (event->button() != Qt::LeftButton) {
			QComboBox::mousePressEvent(event);
			return;
		}
		pressed = true;
		event->accept();
	}
	void mouseReleaseEvent(QMouseEvent* event) override {
		bool clicked = pressed && event->button() == Qt::LeftButton && rect().contains(event->position().toPoint());
		pressed = false;
		if (clicked) { showPopup(); }
		event->accept();
	}
	void paintEvent(QPaintEvent* event) override {
		(void)event;
		QStylePainter painter(this);
		QStyleOptionComboBox option;
		initStyleOption(&option);
		option.currentText = control->shown;
		option.currentIcon = QIcon();
		painter.drawComplexControl(QStyle::CC_ComboBox, option);
		painter.drawControl(QStyle::CE_ComboBoxLabel, option);
	}
};

/* A text field that reports what the input method is composing with the
 * text around it. */
class Field : public QLineEdit {
public:
	explicit Field(BtrcShimControl* owner) : control(owner) {}
	BtrcShimControl* control;

protected:
	void inputMethodEvent(QInputMethodEvent* event) override {
		QLineEdit::inputMethodEvent(event);
		if (event->preeditString().isEmpty()) { return; }
		QString composed = text();
		composed.insert(cursorPosition(), event->preeditString());
		btrcQtControlPush(control, BTRC_SHIM_EVENT_CONTROL_TEXT_CHANGED, 1, composed.toUtf8().constData());
	}
	void keyPressEvent(QKeyEvent* event) override {
		if (event->key() == Qt::Key_Escape) {
			push(control, BTRC_SHIM_EVENT_CONTROL_TEXT_ESCAPED);
			event->accept();
			return;
		}
		QLineEdit::keyPressEvent(event);
	}
};

/* Keep the full text for accessibility and measurement. Only the displayed
 * single line is shortened when the frame is too narrow. */
class Label : public QLabel {
public:
	using QLabel::QLabel;

protected:
	void paintEvent(QPaintEvent* event) override {
		if (wordWrap() || text().contains(QLatin1Char('\n')) || sizeHint().width() <= width()) {
			QLabel::paintEvent(event);
			return;
		}
		QStylePainter painter(this);
		QString line = fontMetrics().elidedText(text(), Qt::ElideRight, contentsRect().width());
		int flags = (int)QStyle::visualAlignment(layoutDirection(), alignment()) | Qt::TextSingleLine;
		painter.drawItemText(contentsRect(), flags, palette(), isEnabled(), line, foregroundRole());
	}
};

/* A picture shown whole and undistorted in its frame. */
class Picture : public QWidget {
public:
	explicit Picture(BtrcShimControl* owner) : control(owner) {}
	BtrcShimControl* control;

protected:
	void paintEvent(QPaintEvent* event) override {
		(void)event;
		PictureFit fit;
		if (!fitPicture(&fit, &control->crop, control->picture.width(), control->picture.height(), width(), height())) { return; }
		QRectF src(fit.sourceX, fit.sourceY, fit.sourceWidth, fit.sourceHeight);
		QRectF target(fit.x, fit.y, fit.width, fit.height);
		QPainter painter(this);
		painter.setRenderHint(QPainter::SmoothPixmapTransform);
		painter.drawImage(target, control->picture, src);
	}
};

/* One colour with rounded corners and a border inside the frame. */
class Fill : public QWidget {
public:
	explicit Fill(BtrcShimControl* owner) : control(owner) {}
	BtrcShimControl* control;

protected:
	void paintEvent(QPaintEvent* event) override {
		(void)event;
		QPainter painter(this);
		painter.setRenderHint(QPainter::Antialiasing, control->radius > 0.0 || control->borderWidth > 0.0);
		QRectF frame(rect());
		FillGeometry border;
		fitBorder(&border, frame.width(), frame.height(), control->radius, control->borderWidth);
		QPainterPath shape;
		shape.addRoundedRect(frame, border.radius, border.radius);
		painter.fillPath(shape, control->fill);
		if (control->borderWidth > 0.0 && control->border.alpha() > 0) {
			double inset = border.inset;
			QPainterPath edge;
			edge.addRoundedRect(frame.adjusted(inset, inset, -inset, -inset), border.innerRadius, border.innerRadius);
			painter.strokePath(edge, QPen(control->border, control->borderWidth));
		}
	}
};

void levelColor(BtrcShimControl* control, double value) {
	QColor color = QColor::fromRgb(levelInk(value, control->warning, control->critical));
	recolor(control->widget, QPalette::Highlight, true, color);
}

void sliderEscape(BtrcShimControl* control) { push(control, BTRC_SHIM_EVENT_CONTROL_SLIDER_CANCELLED); }

} // namespace

/* Records. */

BtrcShimControl* btrcQtControlNew(unsigned int id, QWidget* widget) {
	auto* control = new BtrcShimControl;
	control->id = id;
	control->widget = widget;
	control->slot = new Slot(control);
	/* The slot itself would otherwise intercept hits over a passive child. */
	control->slot->setAttribute(Qt::WA_TransparentForMouseEvents, widget->testAttribute(Qt::WA_TransparentForMouseEvents));
	control->slot->hide();
	widget->setParent(control->slot);
	widget->installEventFilter(new Keeper(control));
	return control;
}

BtrcShimControl* btrcQtControlNewPart(unsigned int id, QWidget* widget) {
	auto* control = new BtrcShimControl;
	control->id = id;
	control->widget = widget;
	control->part = true;
	return control;
}

unsigned int btrcQtControlId(BtrcShimControl* control) { return control->id; }

void btrcQtControlSetWindow(BtrcShimControl* control, BtrcShimWindow* window) { control->window = window; }

void btrcQtControlPushEvent(BtrcShimControl* control, BtrcShimEvent& event, const char* text) {
	if (btrcQtControlClosed(control)) { return; }
	addressControlEvent(&event, control->id, control->window == nullptr ? 0u : control->window->id);
	btrcQtPush(event, text);
}

QWidget* btrcQtControlWidget(BtrcShimControl* control) { return control->widget; }

BtrcShimWindow* btrcQtControlWindow(BtrcShimControl* control) { return control->window; }

bool btrcQtControlClosed(BtrcShimControl* control) { return control == nullptr || control->widget == nullptr; }

void btrcQtControlPush(BtrcShimControl* control, unsigned int type, int data, const char* text, double value) {
	BtrcShimEvent event = {};
	controlEvent(&event, type, data, value);
	btrcQtControlPushEvent(control, event, text);
}

void btrcQtControlOnDestroy(BtrcShimControl* control, void (*release)(void* state), void* state) {
	control->release = release;
	control->state = state;
}

void* btrcQtControlState(BtrcShimControl* control) { return control == nullptr ? nullptr : control->state; }

QImage btrcQtImage(const unsigned char* rgba, int width, int height) {
	if (!validPicture(rgba, width, height)) { return QImage(); }
	QImage straight(rgba, width, height, width * 4, QImage::Format_RGBA8888);
	return straight.convertToFormat(QImage::Format_RGBA8888_Premultiplied);
}

void btrcShimControlDestroy(BtrcShimControl* control) {
	if (control == nullptr) { return; }
	if (control->release != nullptr) { control->release(control->state); }
	/* A part's widget belongs to its view, which let go of it above. */
	QWidget* slot = control->slot;
	control->widget = nullptr;
	control->slot = nullptr;
	delete slot;
	delete control;
}

void btrcShimControlSetEnabled(BtrcShimControl* control, bool enabled) {
	control->widget->setEnabled(enableControl(&control->disabled, CONTROL_DISABLED, enabled));
}

void btrcShimControlSetToolTip(BtrcShimControl* control, const char* text) { control->widget->setToolTip(QString::fromUtf8(controlText(text))); }

/* Qt's accessibility bridge speaks the accessible name over AT-SPI. */
void btrcShimControlSetAccessibilityLabel(BtrcShimControl* control, const char* label) { control->widget->setAccessibleName(QString::fromUtf8(controlText(label))); }

void btrcShimControlFocus(BtrcShimControl* control) {
	if (control->window == nullptr || !control->widget->isVisible()) {
		control->wantsFocus = true;
		return;
	}
	control->widget->setFocus(Qt::OtherFocusReason);
}

/* A size in points, kept fractional: Qt's points are the screen's logical
 * dots per inch over 72. */
void btrcShimControlSetFont(BtrcShimControl* control, double size, bool bold) {
	QFont font = control->widget->font();
	if (size > 0.0) { font.setPointSizeF(size * 72.0 / control->widget->logicalDpiY()); }
	font.setBold(bold);
	control->widget->setFont(font);
}

int btrcShimControlNaturalWidth(BtrcShimControl* control) {
	control->widget->ensurePolished();
	return control->widget->sizeHint().width();
}

int btrcShimControlNaturalHeight(BtrcShimControl* control) {
	control->widget->ensurePolished();
	return control->widget->sizeHint().height();
}

int btrcShimControlNaturalHeightFor(BtrcShimControl* control, int width) {
	control->widget->ensurePolished();
	return control->widget->hasHeightForWidth() ? control->widget->heightForWidth(width) : control->widget->sizeHint().height();
}

/* Placement. */

void btrcQtPlacementBegin(BtrcQtPlacement& placement) {
	placement.placing.clear();
	placement.holes.clear();
	placement.restack = false;
}

void btrcQtPlacementPlace(BtrcQtPlacement& placement, QWidget* container, BtrcShimWindow* window, BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	if (control == nullptr || control->slot == nullptr || control->part) { return; }
	SlotBounds area = visibleSlot(x, y, width, height, clipX, clipY, clipWidth, clipHeight);
	auto* slot = static_cast<Slot*>(control->slot);
	slot->pending = &placement;
	qsizetype index = placement.placing.size();
	if (slot->parentWidget() != container || index >= placement.placed.size() || placement.placed[index].data() != slot) { placement.restack = true; }
	if (slot->parentWidget() != container) { slot->setParent(container); }
	control->window = window;
	slot->setGeometry(slotRect(area));
	control->frame = slotRect(slotContent(area, x, y, width, height));
	control->widget->setGeometry(control->frame);
	control->widget->show();
	placement.placing.append(slot);
}

void btrcQtPlacementHole(BtrcQtPlacement& placement, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	QRect hole = slotRect(visibleSlot(x, y, width, height, clipX, clipY, clipWidth, clipHeight));
	if (!hole.isEmpty()) { placement.holes.append({(int)placement.placing.size(), hole}); }
}

/* Controls the placement did not name leave the container, unless another
 * placement has taken them since; each one placed before a hole has the
 * hole cut out of it. */
void btrcQtPlacementEnd(BtrcQtPlacement& placement, QWidget* container, BtrcShimWindow* window) {
	/* Raising every slot on every layout repaints the window even when
	 * nothing moved. Only a change of parent or order needs a restack. */
	if (placement.restack || placement.placed.size() != placement.placing.size()) {
		for (const QPointer<QWidget>& was : placement.placed) {
			auto* slot = static_cast<Slot*>(was.data());
			if (slot == nullptr || slot->pending == &placement || slot->parentWidget() != container) { continue; }
			slot->hide();
			slot->setParent(nullptr);
			if (slot->control->window == window) { slot->control->window = nullptr; }
		}
		placement.placed.clear();
		for (QWidget* slot : placement.placing) {
			placement.placed.append(slot);
			if (placement.restack) { slot->raise(); }
		}
	}
	for (qsizetype index = 0; index < placement.placing.size(); index++) {
		auto* slot = static_cast<Slot*>(placement.placing[index]);
		slot->pending = nullptr;
		QRegion cut;
		for (const auto& hole : placement.holes) {
			if (hole.first > index && hole.second.intersects(slot->geometry())) { cut += hole.second.translated(-slot->pos()); }
		}
		/* An empty Qt mask removes clipping. Hide a fully covered slot
		 * until a later placement exposes some part of it again. */
		QRegion mask = cut.isEmpty() ? QRegion() : QRegion(slot->rect()).subtracted(cut);
		bool visible = !slot->rect().isEmpty() && (cut.isEmpty() || !mask.isEmpty());
		if (slot->mask() != mask) { slot->setMask(mask); }
		if (slot->isHidden() == visible) { slot->setVisible(visible); }
		BtrcShimControl* control = slot->control;
		if (control->wantsFocus && slot->isVisible()) {
			control->wantsFocus = false;
			control->widget->setFocus(Qt::OtherFocusReason);
		}
	}
	placement.placing.clear();
}

void btrcShimWindowBeginPlacement(BtrcShimWindow* window) { btrcQtPlacementBegin(window->content->placement); }

void btrcShimWindowPlace(BtrcShimWindow* window, BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	btrcQtPlacementPlace(window->content->placement, window->content, window, control, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcShimWindowPlaceHole(BtrcShimWindow* window, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	btrcQtPlacementHole(window->content->placement, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcShimWindowEndPlacement(BtrcShimWindow* window) {
	btrcQtPlacementEnd(window->content->placement, window->content, window);
	btrcQtPlaceSurface(window);
}

/* The controls alone, as Qt draws them, each with the holes above it cut
 * out, over a picture of the content in straight RGBA. */
bool btrcShimWindowDrawControls(BtrcShimWindow* window, unsigned char* pixels, int pixelWidth, int pixelHeight) {
	if (!validPicture(pixels, pixelWidth, pixelHeight) || window->width <= 0) { return false; }
	QImage target(pixels, pixelWidth, pixelHeight, pixelWidth * 4, QImage::Format_RGBA8888);
	target.setDevicePixelRatio((double)pixelWidth / (double)window->width);
	QPainter painter(&target);
	for (QObject* child : window->content->children()) {
		auto* slot = qobject_cast<QWidget*>(child);
		if (slot == nullptr || slot->isHidden()) { continue; }
		QRegion region = slot->mask().isEmpty() ? QRegion(slot->rect()) : slot->mask();
		slot->render(&painter, slot->pos(), region, QWidget::DrawChildren);
	}
	return true;
}

/* A push button. */

BtrcShimControl* btrcShimButtonCreate(unsigned int id, const char* title) {
	auto* button = new Button(nullptr);
	button->setText(QString::fromUtf8(controlText(title)));
	button->setAutoDefault(false);
	BtrcShimControl* control = btrcQtControlNew(id, button);
	button->control = control;
	watch(control);
	QObject::connect(button, &QPushButton::clicked, button, [control] {
		if (control->widget == nullptr) { return; }
		auto* pressed = static_cast<QPushButton*>(control->widget);
		if (pressed->isCheckable()) { pressed->setChecked(control->selected); }
		push(control, BTRC_SHIM_EVENT_CONTROL_ACTIVATED);
	});
	return control;
}

void btrcShimButtonSetTitle(BtrcShimControl* button, const char* title) { static_cast<QPushButton*>(button->widget)->setText(QString::fromUtf8(controlText(title))); }

/* Qt's styles centre a push button's title; one that leads is a style's
 * own choice, which the toolkit leaves to it. */
void btrcShimButtonSetCentered(BtrcShimControl* button, bool centered) {
	(void)button;
	(void)centered;
}

void btrcShimButtonBeginSymbol(BtrcShimControl* button, double size) {
	button->symbolSize = size;
	button->shapes.clear();
	static_cast<Button*>(button->widget)->refreshSymbol();
}

static void appendControlShape(BtrcShimControl* button, const SymbolShape* shape) {
	button->shapes.append(*shape);
	static_cast<Button*>(button->widget)->refreshSymbol();
}

void btrcShimButtonSetBordered(BtrcShimControl* button, bool bordered) { static_cast<QPushButton*>(button->widget)->setFlat(!bordered); }

/* A selected button is a checked one, which Qt's accessibility reports. */
void btrcShimButtonSetSelected(BtrcShimControl* button, bool selected) {
	auto* widget = static_cast<QPushButton*>(button->widget);
	button->selected = selected;
	widget->setCheckable(true);
	widget->setChecked(selected);
}

void btrcShimButtonSetTransparent(BtrcShimControl* button, bool transparent) {
	button->transparent = transparent;
	button->widget->update();
}

/* The primary button is the default one, which Qt's styles draw with the
 * accent; a subtle one is flat. Qt's styles have no destructive button, so
 * a destructive one keeps the style's drawing and takes the negative text
 * colour KDE's colour schemes give such actions (Breeze's NegativeText),
 * through the palette rather than a style sheet. */
void btrcShimButtonSetRole(BtrcShimControl* button, int role) {
	auto* widget = static_cast<QPushButton*>(button->widget);
	widget->setDefault(role == BUTTON_PRIMARY);
	widget->setFlat(role == BUTTON_SUBTLE);
	/* A palette with no colour set takes the window's again. */
	QPalette palette;
	if (role == BUTTON_DESTRUCTIVE) {
		const QColor negative(0xda, 0x44, 0x53);
		for (QPalette::ColorGroup group : {QPalette::Active, QPalette::Inactive}) { palette.setColor(group, QPalette::ButtonText, negative); }
	}
	widget->setPalette(palette);
}

/* Text. */

BtrcShimControl* btrcShimLabelCreate(unsigned int id, const char* text) {
	auto* label = new Label(QString::fromUtf8(controlText(text)));
	label->setAttribute(Qt::WA_TransparentForMouseEvents);
	label->setTextFormat(Qt::PlainText);
	label->setAlignment(Qt::AlignLeading | Qt::AlignVCenter);
	return btrcQtControlNew(id, label);
}

void btrcShimLabelSetText(BtrcShimControl* label, const char* text) { static_cast<QLabel*>(label->widget)->setText(QString::fromUtf8(controlText(text))); }

/* Secondary text takes the palette's dimmer text. */
void btrcShimLabelSetSecondary(BtrcShimControl* label, bool secondary) { label->widget->setForegroundRole(secondary ? QPalette::PlaceholderText : QPalette::WindowText); }

void btrcShimLabelSetCentered(BtrcShimControl* label, bool centered) { btrcShimLabelSetAlignment(label, centered ? CONTROL_CENTER : CONTROL_LEADING); }

void btrcShimLabelSetWrapping(BtrcShimControl* label, bool wrapping) {
	auto* widget = static_cast<QLabel*>(label->widget);
	widget->setWordWrap(wrapping);
	widget->setAlignment((widget->alignment() & Qt::AlignHorizontal_Mask) | (wrapping ? Qt::AlignTop : Qt::AlignVCenter));
}

void btrcShimLabelSetMonospacedDigits(BtrcShimControl* label, bool enabled) {
	QFont font = label->widget->font();
	if (enabled) { font.setFeature(QFont::Tag("tnum"), 1); }
	else { font.unsetFeature(QFont::Tag("tnum")); }
	label->widget->setFont(font);
}

void btrcShimLabelSetColor(BtrcShimControl* label, bool custom, int red, int green, int blue, int alpha) {
	recolor(label->widget, QPalette::WindowText, custom, colorOf(red, green, blue, alpha));
	recolor(label->widget, QPalette::PlaceholderText, custom, colorOf(red, green, blue, alpha));
}

static Qt::Alignment horizontalAlignment(int alignment) {
	static constexpr Qt::AlignmentFlag flags[] = {Qt::AlignLeading, Qt::AlignHCenter, Qt::AlignTrailing};
	return flags[controlAlignment(alignment)];
}

void btrcShimLabelSetAlignment(BtrcShimControl* label, int alignment) {
	Qt::Alignment horizontal = horizontalAlignment(alignment);
	auto* widget = static_cast<QLabel*>(label->widget);
	widget->setAlignment(horizontal | (widget->wordWrap() ? Qt::AlignTop : Qt::AlignVCenter));
}

/* A spinner: Qt Widgets' busy indicator is a progress bar with no range,
 * which the style animates. A stopped one shows nothing. */
BtrcShimControl* btrcShimSpinnerCreate(unsigned int id) {
	auto* box = new QWidget;
	box->setAttribute(Qt::WA_TransparentForMouseEvents);
	auto* column = new QVBoxLayout(box);
	column->setContentsMargins(0, 0, 0, 0);
	auto* bar = new QProgressBar;
	bar->setRange(0, 0);
	bar->setTextVisible(false);
	/* A stopped spinner shows nothing but keeps its room. */
	QSizePolicy policy(QSizePolicy::Expanding, QSizePolicy::Fixed);
	policy.setRetainSizeWhenHidden(true);
	bar->setSizePolicy(policy);
	column->addWidget(bar, 0, Qt::AlignVCenter);
	bar->hide();
	return btrcQtControlNew(id, box);
}

void btrcShimSpinnerSetRunning(BtrcShimControl* spinner, bool running) {
	auto* bar = spinner->widget->findChild<QProgressBar*>();
	if (bar != nullptr) { bar->setVisible(running); }
}

void btrcShimSpinnerSetColor(BtrcShimControl* spinner, bool custom, int red, int green, int blue, int alpha) {
	auto* bar = spinner->widget->findChild<QProgressBar*>();
	if (bar != nullptr) { recolor(bar, QPalette::Highlight, custom, colorOf(red, green, blue, alpha)); }
}

/* A capacity bar. */

BtrcShimControl* btrcShimLevelCreate(unsigned int id, double warning, double critical) {
	auto* bar = new QProgressBar;
	bar->setAttribute(Qt::WA_TransparentForMouseEvents);
	bar->setRange(0, LEVEL_SPAN);
	bar->setTextVisible(false);
	BtrcShimControl* control = btrcQtControlNew(id, bar);
	control->warning = warning;
	control->critical = critical;
	levelColor(control, 0.0);
	return control;
}

void btrcShimLevelSetValue(BtrcShimControl* level, double value) {
	double clamped = unitValue(value);
	static_cast<QProgressBar*>(level->widget)->setValue(levelPosition(clamped));
	levelColor(level, clamped);
}

/* A horizontal slider that never moves itself: whatever a person asks for
 * is reported, and the slider stays where BTRC put it until BTRC moves it. */
BtrcShimControl* btrcShimSliderCreate(unsigned int id) {
	auto* slider = new QSlider(Qt::Horizontal);
	slider->setRange(0, SLIDER_SPAN);
	BtrcShimControl* control = btrcQtControlNew(id, slider);
	watch(control)->escape = sliderEscape;
	QObject::connect(slider, &QSlider::sliderPressed, slider, [control] { push(control, BTRC_SHIM_EVENT_CONTROL_SLIDER_PRESSED); });
	QObject::connect(slider, &QSlider::sliderReleased, slider, [control] { push(control, BTRC_SHIM_EVENT_CONTROL_SLIDER_RELEASED); });
	QObject::connect(slider, &QAbstractSlider::actionTriggered, slider, [control, slider](int action) {
		static constexpr SliderSteps steps = {
			QAbstractSlider::SliderSingleStepSub, QAbstractSlider::SliderSingleStepAdd,
			QAbstractSlider::SliderPageStepSub, QAbstractSlider::SliderPageStepAdd
		};
		int change = sliderAction(action, QAbstractSlider::SliderToMinimum, QAbstractSlider::SliderToMaximum, {&steps, 1});
		double asked = sliderValue(&control->slider, slider->sliderPosition());
		slider->setSliderPosition(control->slider.position);
		btrcQtControlPush(control, BTRC_SHIM_EVENT_CONTROL_SLIDER_CHANGED, change, nullptr, asked);
	});
	return control;
}

void btrcShimSliderSet(BtrcShimControl* slider, double minimum, double maximum, double step, double value) {
	auto* widget = static_cast<QSlider*>(slider->widget);
	configureSlider(&slider->slider, minimum, maximum, step, value);
	widget->setSingleStep(slider->slider.single);
	widget->setPageStep(slider->slider.page);
	QSignalBlocker quiet(widget);
	widget->setValue(slider->slider.position);
}

void btrcShimSliderSetAccentColor(BtrcShimControl* slider, bool custom, int red, int green, int blue, int alpha) { recolor(slider->widget, QPalette::Highlight, custom, colorOf(red, green, blue, alpha)); }

/* Qt's styles draw the groove from their own roles, which a colour for the
 * track would only fight. */
void btrcShimSliderSetTrackColor(BtrcShimControl* slider, bool custom, int red, int green, int blue, int alpha) {
	(void)slider;
	(void)custom;
	(void)red;
	(void)green;
	(void)blue;
	(void)alpha;
}

/* A select: Qt's combo box with the list it pops up. */

static void selectEscape(BtrcShimControl* control) {
	escapeSelection(&control->popupState);
	static_cast<QComboBox*>(control->widget)->hidePopup();
}

BtrcShimControl* btrcShimSelectCreate(unsigned int id) {
	auto* select = new Select(nullptr);
	select->setSizeAdjustPolicy(QComboBox::AdjustToContents);
	BtrcShimControl* control = btrcQtControlNew(id, select);
	select->control = control;
	watch(control);
	auto* escape = new Watcher(control, select->view(), false);
	escape->escape = selectEscape;
	select->view()->installEventFilter(escape);
	QObject::connect(select, &QComboBox::highlighted, select, [control](int index) {
		if (previewCandidate(control->popupState, index)) { push(control, BTRC_SHIM_EVENT_CONTROL_SELECT_CANDIDATE, index); }
	});
	QObject::connect(select, &QComboBox::activated, select, [control, select](int index) {
		QSignalBlocker quiet(select);
		select->setCurrentIndex(control->marked);
		push(control, BTRC_SHIM_EVENT_CONTROL_SELECT_CHOSEN, index);
	});
	return control;
}

void btrcShimSelectClear(BtrcShimControl* select) {
	QSignalBlocker quiet(select->widget);
	static_cast<QComboBox*>(select->widget)->clear();
}

void btrcShimSelectAppend(BtrcShimControl* select, const char* title, bool enabled) {
	auto* combo = static_cast<QComboBox*>(select->widget);
	QSignalBlocker quiet(combo);
	combo->addItem(QString::fromUtf8(controlText(title)));
	if (auto* model = qobject_cast<QStandardItemModel*>(combo->model())) { model->item(combo->count() - 1)->setEnabled(enabled); }
}

void btrcShimSelectShow(BtrcShimControl* select, int selected, const char* shown, bool available) {
	auto* combo = static_cast<QComboBox*>(select->widget);
	select->marked = selected;
	select->shown = QString::fromUtf8(controlText(shown));
	QSignalBlocker quiet(combo);
	combo->setCurrentIndex(selected);
	combo->setEnabled(enableControl(&select->disabled, SELECT_UNAVAILABLE, available));
	combo->update();
}

void btrcShimSelectDismiss(BtrcShimControl* select) { static_cast<QComboBox*>(select->widget)->hidePopup(); }

int btrcShimSelectNaturalWidth(BtrcShimControl* select) { return btrcShimControlNaturalWidth(select); }

/* A one-line text field: Qt's line edit, which owns the editing. */

BtrcShimControl* btrcShimTextCreate(unsigned int id, const char* text, const char* placeholder) {
	auto* field = new Field(nullptr);
	field->setText(QString::fromUtf8(controlText(text)));
	field->setPlaceholderText(QString::fromUtf8(controlText(placeholder)));
	BtrcShimControl* control = btrcQtControlNew(id, field);
	field->control = control;
	watch(control);
	QObject::connect(field, &QLineEdit::textEdited, field, [control](const QString& now) { btrcQtControlPush(control, BTRC_SHIM_EVENT_CONTROL_TEXT_CHANGED, 0, now.toUtf8().constData()); });
	QObject::connect(field, &QLineEdit::returnPressed, field, [control] { push(control, BTRC_SHIM_EVENT_CONTROL_TEXT_ACTIVATED); });
	return control;
}

void btrcShimTextSet(BtrcShimControl* field, const char* text) {
	auto* edit = static_cast<QLineEdit*>(field->widget);
	QString wanted = QString::fromUtf8(controlText(text));
	if (edit->text() != wanted) { edit->setText(wanted); }
}

void btrcShimTextSetPlaceholder(BtrcShimControl* field, const char* placeholder) { static_cast<QLineEdit*>(field->widget)->setPlaceholderText(QString::fromUtf8(controlText(placeholder))); }

void btrcShimTextSetAlignment(BtrcShimControl* field, int alignment) {
	Qt::Alignment horizontal = horizontalAlignment(alignment);
	static_cast<QLineEdit*>(field->widget)->setAlignment(horizontal | Qt::AlignVCenter);
}

void btrcShimTextSetBorderless(BtrcShimControl* field, bool borderless) { static_cast<QLineEdit*>(field->widget)->setFrame(!borderless); }

/* A picture. */

BtrcShimControl* btrcShimPictureCreate(unsigned int id) {
	auto* picture = new Picture(nullptr);
	picture->setAttribute(Qt::WA_TransparentForMouseEvents);
	BtrcShimControl* control = btrcQtControlNew(id, picture);
	picture->control = control;
	return control;
}

void btrcShimPictureSet(BtrcShimControl* picture, const unsigned char* pixels, int width, int height) {
	picture->picture = btrcQtImage(pixels, width, height);
	picture->widget->update();
}

void btrcShimPictureSetSourceRect(BtrcShimControl* picture, bool active, double x, double y, double width, double height) {
	if (btrcQtControlClosed(picture)) { return; }
	if (updatePictureCrop(&picture->crop, active, x, y, width, height)) { picture->widget->update(); }
}

/* A fill. */

BtrcShimControl* btrcShimFillCreate(unsigned int id) {
	auto* fill = new Fill(nullptr);
	fill->setAttribute(Qt::WA_TransparentForMouseEvents);
	BtrcShimControl* control = btrcQtControlNew(id, fill);
	fill->control = control;
	return control;
}

void btrcShimFillSet(BtrcShimControl* fill, int red, int green, int blue, int alpha, double radius) {
	fill->fill = colorOf(red, green, blue, alpha);
	fill->radius = qMax(0.0, radius);
	fill->widget->update();
}

void btrcShimFillSetBorder(BtrcShimControl* fill, int red, int green, int blue, int alpha, double width) {
	fill->border = colorOf(red, green, blue, alpha);
	fill->borderWidth = qMax(0.0, width);
	fill->widget->update();
}

/* A scroll bar for a view BTRC scrolls itself. */

BtrcShimControl* btrcShimScrollbarCreate(unsigned int id, bool vertical) {
	auto* bar = new QScrollBar(vertical ? Qt::Vertical : Qt::Horizontal);
	BtrcShimControl* control = btrcQtControlNew(id, bar);
	control->vertical = vertical;
	QObject::connect(bar, &QAbstractSlider::actionTriggered, bar, [control, bar](int action) {
		(void)action;
		btrcQtControlPush(control, BTRC_SHIM_EVENT_CONTROL_SCROLLBAR_CHANGED, control->vertical ? 1 : 0, nullptr, scrollOffset(bar->sliderPosition()));
	});
	return control;
}

void btrcShimScrollbarSet(BtrcShimControl* bar, double offset, double viewport, double content) {
	auto* widget = static_cast<QScrollBar*>(bar->widget);
	QSignalBlocker quiet(widget);
	Scrollbar range;
	configureScrollbar(&range, offset, viewport, content);
	widget->setRange(0, range.maximum);
	widget->setPageStep(range.page);
	widget->setSingleStep(range.single);
	widget->setValue(range.position);
}

/* Native switch-role toggle control (ShimControls.h). */
BtrcShimControl* btrcShimSwitchCreate(unsigned int id, bool on) {
	auto* box = new QCheckBox();
	box->setChecked(on);
	box->setAccessibleDescription(QStringLiteral("switch"));
	BtrcShimControl* control = btrcQtControlNew(id, box);
	QObject::connect(box, &QAbstractButton::toggled, box, [control](bool checked) {
		btrcQtControlPush(control, BTRC_SHIM_EVENT_CONTROL_ACTIVATED, checked ? 1 : 0);
	});
	return control;
}

void btrcShimSwitchSet(BtrcShimControl* control, bool on) {
	if (btrcQtControlClosed(control)) { return; }
	auto* box = static_cast<QCheckBox*>(control->widget);
	QSignalBlocker quiet(box);
	box->setChecked(on);
}

const BtrcShimSwitchFamily btrcQtSwitchFamily = {
	.size = sizeof(BtrcShimSwitchFamily),
	.switchCreate = btrcShimSwitchCreate,
	.switchSet = btrcShimSwitchSet,
};

const BtrcShimPictureCropFamily btrcQtPictureCropFamily = {
	.size = sizeof(BtrcShimPictureCropFamily),
	.pictureSetSourceRect = btrcShimPictureSetSourceRect,
};

/* Native linked QPushButton / QButtonGroup segmented control (ShimControls.h). */
BtrcShimControl* btrcShimSegmentedCreate(unsigned int id) {
	auto* container = new QWidget();
	auto* layout = new QHBoxLayout(container);
	layout->setContentsMargins(0, 0, 0, 0);
	layout->setSpacing(0);
	container->setMinimumHeight(SEGMENT_HEIGHT);
	auto* group = new QButtonGroup(container);
	group->setExclusive(false);
	BtrcShimControl* control = btrcQtControlNew(id, container);
	control->segmentedGroup = group;
	QObject::connect(group, &QButtonGroup::idClicked, container, [control](int chosen) {
		btrcShimSegmentedSetSelected(control, chosen);
		btrcQtControlPush(control, BTRC_SHIM_EVENT_CONTROL_ACTIVATED, chosen);
	});
	return control;
}

void btrcShimSegmentedClear(BtrcShimControl* control) {
	if (btrcQtControlClosed(control) || control->segmentedGroup == nullptr) { return; }
	auto* layout = static_cast<QHBoxLayout*>(control->widget->layout());
	const auto buttons = control->segmentedGroup->buttons();
	for (QAbstractButton* btn : buttons) {
		control->segmentedGroup->removeButton(btn);
		if (layout != nullptr) { layout->removeWidget(btn); }
		delete btn;
	}
}

void btrcShimSegmentedAppend(BtrcShimControl* control, const char* label, const char* symbol, bool enabled) {
	if (btrcQtControlClosed(control) || control->segmentedGroup == nullptr) { return; }
	auto* layout = static_cast<QHBoxLayout*>(control->widget->layout());
	int index = static_cast<int>(control->segmentedGroup->buttons().size());
	auto* btn = new QPushButton(QString::fromUtf8(controlText(label)), control->widget);
	btn->setCheckable(true);
	btn->setEnabled(enabled);
	btn->setMinimumHeight(SEGMENT_HEIGHT);
	if (textPresent(symbol)) {
		btn->setIcon(QIcon::fromTheme(QString::fromUtf8(symbol)));
	}
	control->segmentedGroup->addButton(btn, index);
	if (layout != nullptr) { layout->addWidget(btn); }
}

void btrcShimSegmentedSetSelected(BtrcShimControl* control, int index) {
	if (control == nullptr || control->segmentedGroup == nullptr) { return; }
	const auto buttons = control->segmentedGroup->buttons();
	for (QAbstractButton* btn : buttons) {
		QSignalBlocker quiet(btn);
		btn->setChecked(control->segmentedGroup->id(btn) == index);
	}
}

void btrcShimSegmentedSetSegmentIcon(BtrcShimControl* control, int index, const char* symbol) {
	if (control == nullptr || control->segmentedGroup == nullptr) { return; }
	QAbstractButton* btn = control->segmentedGroup->button(index);
	if (btn == nullptr) { return; }
	if (textPresent(symbol)) {
		btn->setIcon(QIcon::fromTheme(QString::fromUtf8(symbol)));
	} else {
		btn->setIcon(QIcon());
	}
}

void btrcShimSegmentedSetSegmentEnabled(BtrcShimControl* control, int index, bool enabled) {
	if (control == nullptr || control->segmentedGroup == nullptr) { return; }
	QAbstractButton* btn = control->segmentedGroup->button(index);
	if (btn == nullptr) { return; }
	btn->setEnabled(enabled);
}

const BtrcShimSegmentedFamily btrcQtSegmentedFamily = {
	.size = sizeof(BtrcShimSegmentedFamily),
	.segmentedCreate = btrcShimSegmentedCreate,
	.segmentedClear = btrcShimSegmentedClear,
	.segmentedAppend = btrcShimSegmentedAppend,
	.segmentedSetSelected = btrcShimSegmentedSetSelected,
	.segmentedSetSegmentIcon = btrcShimSegmentedSetSegmentIcon,
	.segmentedSetSegmentEnabled = btrcShimSegmentedSetSegmentEnabled,
};
