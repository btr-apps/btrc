/* btrc-native-justification: abi — Qt is C++: its classes, slots and signal connections cannot cross the opaque C++ owner projection, which has no callbacks, and [[native.toolkits]] builds only native sources. */
/* The Qt toolkit's composite views (ShimViews.h) as KDE applications have
 * them: a QToolBar under the menu bar, QSplitter split views, a QTreeView
 * over BTRC's rows (as Dolphin's details view), Qt::Popup popovers, a
 * window-modal QDialog with a QDialogButtonBox, and QTabWidget tab views.
 *
 * Every view is a control (Controls.cpp) whose state is one of the records
 * below; each starts with its kind, so a function handed another control
 * does nothing. A host is a widget with a placement of its own, like the
 * window's content, that names the view it belongs to. */
#include "Qt.h"
#include "../SymbolNames.h"
#include <QtCore/QHash>
#include <QtCore/QItemSelectionModel>
#include <QtCore/QSet>
#include <QtCore/QTimer>
#include <QtGui/QAction>
#include <QtGui/QIcon>
#include <QtGui/QMouseEvent>
#include <QtGui/QPainter>
#include <QtWidgets/QAbstractItemView>
#include <QtWidgets/QApplication>
#include <QtWidgets/QDialog>
#include <QtWidgets/QDialogButtonBox>
#include <QtWidgets/QFrame>
#include <QtWidgets/QHeaderView>
#include <QtWidgets/QLineEdit>
#include <QtWidgets/QMenu>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QSplitter>
#include <QtWidgets/QStyledItemDelegate>
#include <QtWidgets/QTabBar>
#include <QtWidgets/QTabWidget>
#include <QtWidgets/QToolBar>
#include <QtWidgets/QToolButton>
#include <QtWidgets/QTreeView>
#include <QtWidgets/QTreeWidget>
#include <QtWidgets/QVBoxLayout>
#include <cstring>
#include <math.h>

namespace {

struct ToolItem {
	int item;
	int kind;
	QAction* action;
	QLineEdit* search;
};

void nativeToolCheck(ToolItem* item, bool checked) { item->action->setChecked(checked); }

void nativeSearchFocus(ToolItem* item) {
	if (item->search->isEnabled()) { item->search->setFocus(Qt::ShortcutFocusReason); }
}

void nativeSearchText(ToolItem* item, const char* text) {
	const auto value = QString::fromUtf8(text == nullptr ? "" : text);
	if (item->search->text() != value) { item->search->setText(value); }
}

struct Table;
struct RowChange;
struct TableSelection;
void nativeChangeRows(Table* table, RowChange change);
void nativeSelectRows(Table* table, TableSelection selection);
void nativeSortRows(Table* table, int section, bool ascending);
void showSortIndicator(Table* table, int section, bool ascending);
void queueVisibleRows(Table* table);
bool markWanted(Table* table, int row);
struct RowSpan;
struct SelectedRows { QItemSelection ranges; };
RowSpan selectedRange(const SelectedRows* selection, int index);
int pendingRow(Table* table);
bool pendingContains(Table* table, int row);
void consumePending(Table* table, int first, int count);
void sendViewEvent(BtrcShimControl* view, BtrcShimEvent* event, const char* text) { btrcQtControlPushEvent(view, *event, text); }
#include "QtViewsPolicy.generated.h"

struct Record {
	explicit Record(int what) : kind(what) {}
	virtual ~Record() = default;
	int kind;
};

template <typename T>
T* recordOf(BtrcShimControl* control, int kind) {
	auto* record = control == nullptr ? nullptr : static_cast<Record*>(btrcQtControlState(control));
	return record != nullptr && record->kind == kind ? static_cast<T*>(record) : nullptr;
}

QString textOf(const char* text) { return QString::fromUtf8(text == nullptr ? "" : text); }

/* The theme's icon for a symbol: the first of its freedesktop names the
 * theme has, as Breeze names them, then the symbolic one. */
QIcon iconOf(const char* symbol) {
	const char* names = btrcToolkitSymbolNames(symbol);
	if (names == nullptr) { return QIcon(); }
	for (const QString& name : QString::fromUtf8(names).split(QLatin1Char(' '), Qt::SkipEmptyParts)) {
		if (QIcon::hasThemeIcon(name)) { return QIcon::fromTheme(name); }
		if (QIcon::hasThemeIcon(name + QStringLiteral("-symbolic"))) { return QIcon::fromTheme(name + QStringLiteral("-symbolic")); }
	}
	return QIcon();
}

bool windowAlive(BtrcShimWindow* window) { return window != nullptr && btrcQtWindowWithId(window->id) == window; }

/* Hosts. */

class Host;
void onSplitHostResized(Host* host);
void onDialogPlaced(Host* host);
bool resolveHostFrame(Host* host, QWidget*& reference, int& exposed);
void reportSiblingHosts(Host* host);

class Host : public QWidget, public Record {
public:
	Host(BtrcShimControl* owner, int at) : Record(KIND_HOST), view(owner), index(at) { setAttribute(Qt::WA_NoSystemBackground); }
	BtrcShimControl* view;
	BtrcShimControl* control = nullptr;
	int index;
	BtrcQtPlacement placement;
	QSize natural = QSize(0, 0);
	ViewFrame reported = {};
	bool closing = false;
	QSize sizeHint() const override { return natural; }

	~Host() override { closing = true; view = nullptr; }

	void reportFrame() {
		if (closing || view == nullptr || btrcQtControlClosed(view) || btrcQtControlWindow(view) == nullptr) { return; }
		QWidget* reference = nullptr;
		int exposed = 0;
		QPoint origin(0, 0);
		if (resolveHostFrame(this, reference, exposed) && exposed == 1 && reference != nullptr) {
			if (reference->isAncestorOf(this)) {
				origin = mapTo(reference, QPoint(0, 0));
			} else {
				exposed = -1;
			}
		}
		if (reportViewFrame(view, index, &reported, width(), height(), origin.x(), origin.y(), exposed, true)) {
			onSplitHostResized(this);
		}
	}

protected:
	void resizeEvent(QResizeEvent* event) override {
		QWidget::resizeEvent(event);
		reportFrame();
		reportSiblingHosts(this);
	}
	void moveEvent(QMoveEvent* event) override {
		QWidget::moveEvent(event);
		reportFrame();
	}
	void showEvent(QShowEvent* event) override {
		QWidget::showEvent(event);
		reportFrame();
	}
	void hideEvent(QHideEvent* event) override {
		QWidget::hideEvent(event);
		reportFrame();
	}
};

Host* hostNew(BtrcShimControl* view, int index) {
	auto* host = new Host(view, index);
	host->control = btrcQtControlNewPart(btrcQtControlId(view), host);
	btrcQtControlOnDestroy(host->control, nullptr, static_cast<Record*>(host));
	return host;
}

/* The host's control goes; its widget goes with the view's widgets. */
void hostRelease(Host* host) {
	if (host == nullptr) { return; }
	host->closing = true;
	host->view = nullptr;
	if (host->control == nullptr) { return; }
	BtrcShimControl* control = host->control;
	host->control = nullptr;
	btrcShimControlDestroy(control);
}

Host* hostOf(BtrcShimControl* control) { return recordOf<Host>(control, KIND_HOST); }

BtrcShimWindow* hostWindow(Host* host) { return btrcQtControlWindow(host->view); }

} // namespace

void btrcShimHostBeginPlacement(BtrcShimControl* control) {
	Host* host = hostOf(control);
	if (host != nullptr) { btrcQtPlacementBegin(host->placement); }
}

void btrcShimHostPlace(BtrcShimControl* control, BtrcShimControl* placed, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	Host* host = hostOf(control);
	if (host != nullptr && !btrcQtControlClosed(placed)) { btrcQtPlacementPlace(host->placement, host, hostWindow(host), placed, x, y, width, height, clipX, clipY, clipWidth, clipHeight); }
}

void btrcShimHostPlaceHole(BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	Host* host = hostOf(control);
	if (host != nullptr) { btrcQtPlacementHole(host->placement, x, y, width, height, clipX, clipY, clipWidth, clipHeight); }
}

void btrcShimHostEndPlacement(BtrcShimControl* control) {
	Host* host = hostOf(control);
	if (host == nullptr) { return; }
	btrcQtPlacementEnd(host->placement, host, hostWindow(host));
	host->reportFrame();
	onDialogPlaced(host);
}

double btrcShimHostWidth(BtrcShimControl* control) {
	Host* host = hostOf(control);
	return host == nullptr ? 0.0 : (double)host->width();
}

double btrcShimHostHeight(BtrcShimControl* control) {
	Host* host = hostOf(control);
	return host == nullptr ? 0.0 : (double)host->height();
}

/* The toolbar: a QToolBar at the top of the main window, which takes its
 * height from the content as Qt lays the window out, so the content has
 * no inset. */

namespace {

struct Toolbar : Record {
	Toolbar() : Record(KIND_TOOLBAR) {}
	BtrcShimControl* control = nullptr;
	BtrcShimWindow* window = nullptr;
	QPointer<QToolBar> bar;
	QList<ToolItem> items;
	bool silent = false;
};

Toolbar* toolbarOf(BtrcShimControl* control) { return recordOf<Toolbar>(control, KIND_TOOLBAR); }

ToolItem* findItem(Toolbar* toolbar, int item) {
	return toolbar == nullptr ? nullptr : viewTool({toolbar->items.data(), (int)toolbar->items.size()}, item);
}

void releaseToolbar(void* state) {
	auto* toolbar = static_cast<Toolbar*>(static_cast<Record*>(state));
	delete toolbar->bar.data();
	delete toolbar;
}

/* A symbol shows as the icon, with the label as its tooltip; without one
 * the label is the item's text. */
void labelAction(QAction* action, const char* label, const char* symbol, const char* toolTip) {
	QIcon icon = iconOf(symbol);
	action->setText(textOf(label));
	action->setIcon(icon);
	action->setToolTip(textOf(viewToolTip(label, toolTip, true)));
}

} // namespace

BtrcShimControl* btrcShimToolbarCreate(BtrcShimWindow* window, unsigned int id) {
	if (!windowAlive(window)) { return nullptr; }
	auto* toolbar = new Toolbar;
	toolbar->window = window;
	toolbar->bar = new QToolBar(window->window);
	toolbar->bar->setMovable(false);
	toolbar->bar->setFloatable(false);
	toolbar->bar->toggleViewAction()->setVisible(false);
	toolbar->bar->setToolButtonStyle(Qt::ToolButtonFollowStyle);
	window->window->addToolBar(Qt::TopToolBarArea, toolbar->bar);
	toolbar->control = btrcQtControlNewPart(id, toolbar->bar);
	btrcQtControlSetWindow(toolbar->control, window);
	btrcQtControlOnDestroy(toolbar->control, releaseToolbar, static_cast<Record*>(toolbar));
	return toolbar->control;
}

void btrcShimToolbarAddButton(BtrcShimControl* control, int item, const char* label, const char* symbol, const char* toolTip) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == nullptr) { return; }
	QAction* action = toolbar->bar->addAction(QString());
	labelAction(action, label, symbol, toolTip);
	QObject::connect(action, &QAction::triggered, action, [control, item] { viewAction(control, BTRC_SHIM_EVENT_TOOLBAR_ITEM, item); });
	toolbar->items.append({item, VIEW_BUTTON, action, nullptr});
}

void btrcShimToolbarAddToggle(BtrcShimControl* control, int item, const char* label, const char* symbol, bool checked) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == nullptr) { return; }
	QAction* action = toolbar->bar->addAction(QString());
	labelAction(action, label, symbol, nullptr);
	action->setCheckable(true);
	action->setChecked(checked);
	QObject::connect(action, &QAction::toggled, action, [control, item](bool on) {
		Toolbar* owner = toolbarOf(control);
		if (owner != nullptr && !owner->silent) { viewToggle(control, BTRC_SHIM_EVENT_TOOLBAR_TOGGLE, item, on); }
	});
	toolbar->items.append({item, VIEW_TOGGLE, action, nullptr});
}

void btrcShimToolbarAddMenu(BtrcShimControl* control, int item, const char* label, const char* symbol, BtrcShimMenu* menu) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == nullptr) { return; }
	auto* button = new QToolButton(toolbar->bar);
	auto* shown = new QMenu(button);
	QAction* action = new QAction(button);
	labelAction(action, label, symbol, nullptr);
	action->setMenu(shown);
	button->setDefaultAction(action);
	button->setPopupMode(QToolButton::InstantPopup);
	button->setToolButtonStyle(Qt::ToolButtonFollowStyle);
	QObject::connect(shown, &QMenu::aboutToShow, shown, [shown, menu, control] {
		BtrcShimWindow* window = btrcQtControlWindow(control);
		btrcQtBuildMenu(shown, menu, window == nullptr ? 0u : window->id);
	});
	QAction* placed = toolbar->bar->addWidget(button);
	(void)placed;
	toolbar->items.append({item, VIEW_MENU, action, nullptr});
}

void btrcShimToolbarAddSearch(BtrcShimControl* control, int item, const char* placeholder) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == nullptr) { return; }
	auto* field = new QLineEdit(toolbar->bar);
	field->setPlaceholderText(textOf(placeholder));
	field->setAccessibleName(textOf(placeholder));
	field->setClearButtonEnabled(true);
	field->setMaximumWidth(240);
	QIcon find = iconOf("search");
	if (!find.isNull()) { field->addAction(find, QLineEdit::LeadingPosition); }
	QObject::connect(field, &QLineEdit::textEdited, field, [control, item](const QString& text) {
		QByteArray utf8 = text.toUtf8();
		viewSearch(control, item, utf8.constData());
	});
	QAction* action = toolbar->bar->addWidget(field);
	toolbar->items.append({item, VIEW_SEARCH, action, field});
}

void btrcShimToolbarAddSpace(BtrcShimControl* control, bool flexible) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == nullptr) { return; }
	auto* space = new QWidget(toolbar->bar);
	if (flexible) { space->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Preferred); }
	else { space->setFixedWidth(12); }
	toolbar->bar->addWidget(space);
}

void btrcShimToolbarAddSeparator(BtrcShimControl* control) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar != nullptr) { toolbar->bar->addSeparator(); }
}

void btrcShimToolbarSetItemEnabled(BtrcShimControl* control, int item, bool enabled) {
	ToolItem* entry = findItem(toolbarOf(control), item);
	if (entry != nullptr) { entry->action->setEnabled(enabled); }
}

void btrcShimToolbarSetItemChecked(BtrcShimControl* control, int item, bool checked) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar != nullptr) { setToolCheck(findItem(toolbar, item), &toolbar->silent, checked); }
}

void btrcShimToolbarFocusSearch(BtrcShimControl* control, int item) {
	focusToolSearch(findItem(toolbarOf(control), item));
}

void btrcShimToolbarSetSearchText(BtrcShimControl* control, int item, const char* text) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar != nullptr) { setToolSearch(findItem(toolbar, item), &toolbar->silent, text); }
}

void btrcShimToolbarSetItemLabel(BtrcShimControl* control, int item, const char* label) {
	ToolItem* entry = findItem(toolbarOf(control), item);
	if (entry == nullptr) { return; }
	if (entry->search != nullptr) {
		entry->search->setPlaceholderText(textOf(label));
		entry->search->setAccessibleName(textOf(label));
		return;
	}
	entry->action->setText(textOf(label));
	entry->action->setToolTip(textOf(label));
}

double btrcShimToolbarContentInset(BtrcShimControl* control) {
	(void)control;
	return 0.0;
}

/* Split views: a QSplitter filling the window's content below its
 * controls, its handles dragged as on any KDE window. A pane collapses to
 * nothing and comes back at the width it had. */

namespace {

struct Split : Record {
	Split() : Record(KIND_SPLIT) {}
	BtrcShimControl* control = nullptr;
	BtrcShimWindow* window = nullptr;
	int panes = 0;
	QPointer<QSplitter> splitter;
	QList<QPointer<Host>> hosts;
	Pane widths[MAX_PANES] = {};
	QPointer<QTreeWidget> list;
	QHash<int, QTreeWidgetItem*> items;
	bool silent = false;
};

Split* splitOf(BtrcShimControl* control) { return recordOf<Split>(control, KIND_SPLIT); }

void onSplitHostResized(Host* host) {
	Split* split = splitOf(host->view);
	if (split != nullptr) { splitResized(split->control, host->index, host->width()); }
}

int paneWidth(Split* split, int pane) {
	QList<int> sizes = split->splitter->sizes();
	return pane < sizes.size() ? sizes[pane] : 0;
}

/* A drag that shuts a pane or opens it again reports that. */
void onSplitterMoved(Split* split) {
	const QList<int> sizes = split->splitter->sizes();
	splitterMoved(split->control, split->widths, split->panes, sizes.constData(), (int)sizes.size(), split->silent, split->list != nullptr);
}

void releaseSplit(void* state) {
	auto* split = static_cast<Split*>(static_cast<Record*>(state));
	for (const QPointer<Host>& host : split->hosts) { hostRelease(host.data()); }
	if (windowAlive(split->window) && split->window->content->base.data() == split->splitter.data()) { split->window->content->base = nullptr; }
	for (const QPointer<Host>& host : split->hosts) {
		if (host != nullptr && host->parentWidget() == nullptr) { delete host.data(); }
	}
	delete split->splitter.data();
	delete split;
}

} // namespace

BtrcShimControl* btrcShimSplitCreate(BtrcShimWindow* window, unsigned int id, int panes) {
	if (!windowAlive(window) || panes < 2 || panes > MAX_PANES) { return nullptr; }
	auto* split = new Split;
	split->window = window;
	split->panes = panes;
	split->splitter = new QSplitter(Qt::Horizontal, window->content);
	split->splitter->setChildrenCollapsible(true);
	split->control = btrcQtControlNewPart(id, split->splitter);
	btrcQtControlSetWindow(split->control, window);
	btrcQtControlOnDestroy(split->control, releaseSplit, static_cast<Record*>(split));
	for (int pane = 0; pane < panes; pane++) {
		Host* host = hostNew(split->control, pane);
		split->hosts.append(host);
		split->splitter->addWidget(host);
		split->splitter->setStretchFactor(pane, pane == CONTENT_PANE ? 1 : 0);
	}
	QObject::connect(split->splitter, &QSplitter::splitterMoved, split->splitter, [split] { onSplitterMoved(split); });
	window->content->base = split->splitter;
	split->splitter->setGeometry(window->content->rect());
	split->splitter->lower();
	split->splitter->show();
	return split->control;
}

BtrcShimControl* btrcShimSplitPane(BtrcShimControl* control, int pane) {
	Split* split = splitOf(control);
	return split == nullptr || pane < 0 || pane >= split->panes ? nullptr : split->hosts[pane]->control;
}

/* The pane keeps between its minimum and maximum; the preferred width
 * comes from the content pane, which takes what the others leave. */
void btrcShimSplitSetWidths(BtrcShimControl* control, int pane, double minimum, double preferred, double maximum) {
	Split* split = splitOf(control);
	if (split == nullptr || pane < 0 || pane >= split->panes) { return; }
	QWidget* widget = split->splitter->widget(pane);
	PaneLimits limits = paneLimits(minimum, preferred, maximum, QWIDGETSIZE_MAX);
	widget->setMinimumWidth(limits.minimum);
	widget->setMaximumWidth(limits.maximum);
	if (limits.preferred < 0 || split->widths[pane].collapsed) { return; }
	/* Before the first layout, Qt uses the panes' size hints. */
	split->hosts[pane]->natural = QSize(limits.preferred, 0);
	split->hosts[pane]->updateGeometry();
	QList<int> sizes = split->splitter->sizes();
	if (!preferWidth(sizes.data(), (int)sizes.size(), pane, limits.preferred)) { return; }
	split->silent = true;
	split->splitter->setSizes(sizes);
	split->silent = false;
}

void btrcShimSplitSetCollapsed(BtrcShimControl* control, int pane, bool collapsed) {
	Split* split = splitOf(control);
	if (split == nullptr || pane < 0 || pane >= split->panes) { return; }
	QList<int> sizes = split->splitter->sizes();
	int minimum = split->splitter->widget(pane)->minimumWidth();
	if (!collapsePane(&split->widths[pane], pane, sizes.data(), (int)sizes.size(), minimum, collapsed)) { return; }
	split->silent = true;
	split->splitter->setSizes(sizes);
	split->silent = false;
}

bool btrcShimSplitCollapsed(BtrcShimControl* control, int pane) {
	Split* split = splitOf(control);
	return split != nullptr && pane >= 0 && pane < split->panes && split->widths[pane].collapsed;
}

double btrcShimSplitWidth(BtrcShimControl* control, int pane) {
	Split* split = splitOf(control);
	return split == nullptr || pane < 0 || pane >= split->panes ? 0.0 : (double)paneWidth(split, pane);
}

/* Sidebar rows as tall as the Places panel's, so they are easy to hit. */
class SidebarRows : public QStyledItemDelegate {
public:
	using QStyledItemDelegate::QStyledItemDelegate;
	QSize sizeHint(const QStyleOptionViewItem& option, const QModelIndex& index) const override {
		QSize size = QStyledItemDelegate::sizeHint(option, index);
		size.setHeight(qMax(size.height(), 28));
		return size;
	}
};

/* The sidebar becomes a tree of items in place of its host. */
void btrcShimSplitAddItem(BtrcShimControl* control, int item, int parent, const char* label, const char* symbol) {
	Split* split = splitOf(control);
	if (split == nullptr || split->items.contains(item)) { return; }
	if (split->list == nullptr) {
		split->list = new QTreeWidget;
		split->list->setHeaderHidden(true);
		split->list->setRootIsDecorated(true);
		split->list->setFrameShape(QFrame::NoFrame);
		split->list->setItemDelegate(new SidebarRows(split->list));
		QList<int> sizes = split->splitter->sizes();
		split->silent = true;
		QWidget* host = split->splitter->replaceWidget(0, split->list);
		if (host != nullptr) { host->hide(); }
		split->splitter->setSizes(sizes);
		split->silent = false;
		QObject::connect(split->list, &QTreeWidget::currentItemChanged, split->list, [split](QTreeWidgetItem* current) {
			if (current != nullptr && !split->silent) { viewAction(split->control, BTRC_SHIM_EVENT_SPLIT_ITEM, current->data(0, Qt::UserRole).toInt()); }
		});
	}
	QTreeWidgetItem* above = split->items.value(parent, nullptr);
	auto* entry = above != nullptr ? new QTreeWidgetItem(above) : new QTreeWidgetItem(split->list.data());
	entry->setText(0, textOf(label));
	entry->setIcon(0, iconOf(symbol));
	entry->setData(0, Qt::UserRole, item);
	split->items.insert(item, entry);
	if (above != nullptr) { above->setExpanded(true); }
}

void btrcShimSplitSelectItem(BtrcShimControl* control, int item) {
	Split* split = splitOf(control);
	if (split == nullptr || split->list == nullptr) { return; }
	split->silent = true;
	split->list->setCurrentItem(split->items.value(item, nullptr));
	split->silent = false;
}

/* Tables: a QTreeView over a model of BTRC's rows. Qt asks the model for
 * the rows it shows; one it has no cells for is asked of BTRC with
 * TABLE_VISIBLE, and the cells BTRC hands back repaint those rows. An
 * outline is the same flat model, its first column indented by depth with
 * the style's branch arrow. */

namespace {

struct Cell {
	QString text;
	QString symbol;
	bool checked = false;
};

struct RowCells {
	QList<Cell> cells;
};

class Rows : public QAbstractTableModel {
public:
	explicit Rows(Table* owner) : table(owner) {}
	Table* table;
	int count = 0;
	int rowCount(const QModelIndex& parent) const override { return parent.isValid() ? 0 : count; }
	int columnCount(const QModelIndex& parent) const override;
	QVariant data(const QModelIndex& index, int role) const override;
	QVariant headerData(int section, Qt::Orientation orientation, int role) const override;
	Qt::ItemFlags flags(const QModelIndex& index) const override;
	bool setData(const QModelIndex& index, const QVariant& value, int role) override;
	void appendColumn(const Column& column, const QString& title);
	void changed(int first, int last) { Q_EMIT dataChanged(createIndex(first, 0), createIndex(last, qMax(0, columnCount(QModelIndex()) - 1))); }
	void changed(int row) { changed(row, row); }
	void insert(int first, int last) {
		beginInsertRows(QModelIndex(), first, last);
		count = last + 1;
		endInsertRows();
	}
	void remove(int first, int last) {
		beginRemoveRows(QModelIndex(), first, last);
		count = first;
		endRemoveRows();
	}
};

struct Table : Record {
	Table() : Record(KIND_TABLE) {}
	BtrcShimControl* control = nullptr;
	QTreeView* view = nullptr;
	Rows* rows = nullptr;
	QList<Column> columns;
	QStringList titles;
	QHash<int, Outline> outlines;
	/* An empty entry is a request waiting for BTRC's answer. */
	QHash<int, RowCells> cells;
	QSet<int> wanted;
	bool asking = false;
	bool silent = false;
	SortIndicator sort{-1, true, false};

	int columnIndex(int column) const {
		return viewColumn({columns.constData(), (int)columns.size()}, column);
	}

	const Cell* cell(int row, int at) const {
		auto found = cells.constFind(row);
		return found == cells.constEnd() || at >= found->cells.size() ? nullptr : &found->cells[at];
	}

	void discardRows(RowSpan range, bool keepRange) {
		ChangedRows changes{rows->count, -1};
		for (auto it = cells.begin(); it != cells.end();) {
			if (!discardCachedRow(&changes, it.key(), range, keepRange)) { ++it; continue; }
			wanted.remove(it.key());
			it = cells.erase(it);
		}
		if (changes.last >= changes.first) { rows->changed(changes.first, changes.last); }
	}

	/* Ignore requests Qt made for offscreen sizing or focus. */
	void requestRows() {
		int top = view->indexAt(QPoint(0, 0)).row();
		int bottom = view->indexAt(QPoint(0, view->viewport()->height() - 1)).row();
		discardRows(viewportRows(top, bottom, rows->count), true);
		requestRowsInView(control, this);
	}
};

ViewModel viewModel(Table* table) {
	if (table == nullptr) { return {}; }
	return {table, {table->columns.constData(), (int)table->columns.size()}, table->rows->count, &table->silent};
}

bool markWanted(Table* table, int row) {
	if (table->cells.contains(row)) { return false; }
	table->cells.insert(row, RowCells());
	table->wanted.insert(row);
	return true;
}

void queueVisibleRows(Table* table) {
	QPointer<QTreeView> guard = table->view;
	QTimer::singleShot(0, table->view, [table, guard] {
		if (guard == nullptr) { return; }
		table->requestRows();
		table->asking = false;
	});
}

void nativeChangeRows(Table* table, RowChange change) {
	if (change.added) { table->rows->insert(change.first, change.first + change.added - 1); }
	else {
		table->rows->remove(change.first, change.first + change.removed - 1);
		table->discardRows({0, change.first}, true);
		for (auto it = table->outlines.begin(); it != table->outlines.end();) {
			if (it.key() >= change.first) { it = table->outlines.erase(it); }
			else { ++it; }
		}
	}
}

void nativeSelectRows(Table* table, TableSelection selection) {
	QItemSelectionModel* model = table->view->selectionModel();
	if (selection.clear) { model->clearSelection(); }
	else if (selection.count > 0) {
		int last = selection.first + selection.count - 1;
		QItemSelection range(table->rows->index(selection.first, 0), table->rows->index(last, 0));
		model->select(range, (selection.extend ? QItemSelectionModel::Select : QItemSelectionModel::ClearAndSelect) | QItemSelectionModel::Rows);
	}
}

void showSortIndicator(Table* table, int section, bool ascending) {
	table->view->header()->setSortIndicator(section, ascending ? Qt::AscendingOrder : Qt::DescendingOrder);
}

void nativeSortRows(Table* table, int section, bool ascending) {
	table->sort.section = section;
	table->sort.ascending = ascending;
	showSortIndicator(table, section, ascending);
}

int pendingRow(Table* table) {
	return table->wanted.isEmpty() ? -1 : *table->wanted.constBegin();
}

bool pendingContains(Table* table, int row) { return table->wanted.contains(row); }

void consumePending(Table* table, int first, int count) {
	for (int row = first; row < first + count; row++) { table->wanted.remove(row); }
}

RowSpan selectedRange(const SelectedRows* selection, int index) {
	const QItemSelectionRange& range = selection->ranges.at(index);
	return {range.top(), range.height()};
}

Table* tableOf(BtrcShimControl* control) { return recordOf<Table>(control, KIND_TABLE); }

void Rows::appendColumn(const Column& column, const QString& title) {
	int section = (int)table->columns.size();
	beginInsertColumns(QModelIndex(), section, section);
	table->columns.append(column);
	table->titles.append(title);
	endInsertColumns();
}

int Rows::columnCount(const QModelIndex& parent) const { return parent.isValid() ? 0 : (int)table->columns.size(); }

QVariant Rows::data(const QModelIndex& index, int role) const {
	if (!index.isValid() || index.column() >= table->columns.size()) { return QVariant(); }
	const Cell* cell = table->cell(index.row(), index.column());
	if (cell == nullptr) {
		if (role == Qt::DisplayRole) { wantModelRow(table, &table->asking, index.row()); }
		return QVariant();
	}
	unsigned int flags = table->columns[index.column()].flags;
	switch (role) {
	case Qt::DisplayRole:
	case Qt::EditRole:
		return cell->text;
	case Qt::DecorationRole: {
		QByteArray symbol = cell->symbol.toUtf8();
		QIcon icon = iconOf(symbol.constData());
		return icon.isNull() ? QVariant() : QVariant(icon);
	}
	case Qt::CheckStateRole:
		return columnStyle(flags, 0.0).checkBox ? QVariant(cell->checked ? Qt::Checked : Qt::Unchecked) : QVariant();
	default:
		return QVariant();
	}
}

QVariant Rows::headerData(int section, Qt::Orientation orientation, int role) const {
	if (orientation != Qt::Horizontal || role != Qt::DisplayRole || section >= table->columns.size()) { return QVariant(); }
	return table->titles.at(section);
}

Qt::ItemFlags Rows::flags(const QModelIndex& index) const {
	Qt::ItemFlags flags = Qt::ItemIsEnabled | Qt::ItemIsSelectable;
	if (!index.isValid() || index.column() >= table->columns.size()) { return flags; }
	ColumnStyle style = columnStyle(table->columns.at(index.column()).flags, 0.0);
	if (style.editable) { flags |= Qt::ItemIsEditable; }
	if (style.checkBox) { flags |= Qt::ItemIsUserCheckable; }
	return flags;
}

/* An edit or a check reaches BTRC, which sets the cell it decides on. */
bool Rows::setData(const QModelIndex& index, const QVariant& value, int role) {
	if (!index.isValid() || index.column() >= table->columns.size()) { return false; }
	int column = table->columns[index.column()].column;
	if (role == Qt::EditRole) {
		const Cell* cell = table->cell(index.row(), index.column());
		QString text = value.toString();
		if (cell != nullptr && cell->text == text) { return false; }
		QByteArray utf8 = text.toUtf8();
		editCell(table->control, index.row(), column, utf8.constData());
	} else if (role == Qt::CheckStateRole) {
		bool on = value.toInt() == Qt::Checked;
		changeCheck(table->control, index.row(), column, on);
	}
	return false;
}

/* An outline's first column: indented by depth, with the branch arrow
 * where a row has children; a click on the arrow asks BTRC to expand. */
class OutlineDelegate : public QStyledItemDelegate {
public:
	OutlineDelegate(Table* owner, QObject* parent) : QStyledItemDelegate(parent), table(owner) {}
	Table* table;

	Outline rowOf(int row) const { return table->outlines.value(row); }

	QRect arrow(const QStyleOptionViewItem& option, int depth) const { return QRect(outlinePosition(option.rect.left(), depth, false), option.rect.top(), OUTLINE_INDENT, option.rect.height()); }

	void paint(QPainter* painter, const QStyleOptionViewItem& option, const QModelIndex& index) const override {
		if (index.column() != 0) {
			QStyledItemDelegate::paint(painter, option, index);
			return;
		}
		Outline row = rowOf(index.row());
		QStyleOptionViewItem shifted = option;
		shifted.rect.setLeft(outlinePosition(option.rect.left(), row.depth, true));
		if (row.expandable) {
			QStyleOption branch;
			branch.rect = arrow(option, row.depth);
			branch.palette = option.palette;
			branch.state = QStyle::State_Children | QStyle::State_Item | (row.expanded ? QStyle::State_Open : QStyle::State_None);
			QWidget* widget = table->view;
			widget->style()->drawPrimitive(QStyle::PE_IndicatorBranch, &branch, painter, widget);
		}
		QStyledItemDelegate::paint(painter, shifted, index);
	}

	bool editorEvent(QEvent* event, QAbstractItemModel* model, const QStyleOptionViewItem& option, const QModelIndex& index) override {
		if (index.column() == 0 && event->type() == QEvent::MouseButtonRelease) {
			Outline row = rowOf(index.row());
			auto* mouse = static_cast<QMouseEvent*>(event);
			if (arrow(option, row.depth).contains(mouse->position().toPoint()) && expandRow(table->control, index.row(), row)) { return true; }
		}
		return QStyledItemDelegate::editorEvent(event, model, option, index);
	}
};

void releaseTable(void* state) { delete static_cast<Table*>(static_cast<Record*>(state)); }

} // namespace

BtrcShimControl* btrcShimTableCreate(unsigned int id, bool outline) {
	auto* table = new Table;
	table->view = new QTreeView;
	table->rows = new Rows(table);
	table->rows->setParent(table->view);
	table->view->setModel(table->rows);
	table->view->setRootIsDecorated(false);
	table->view->setItemsExpandable(false);
	table->view->setUniformRowHeights(true);
	table->view->setAllColumnsShowFocus(true);
	table->view->setSelectionMode(QAbstractItemView::ExtendedSelection);
	table->view->setSelectionBehavior(QAbstractItemView::SelectRows);
	table->view->setEditTriggers(QAbstractItemView::DoubleClicked | QAbstractItemView::EditKeyPressed);
	table->view->header()->setSectionsMovable(false);
	table->view->header()->setStretchLastSection(true);
	if (outline) { table->view->setItemDelegateForColumn(0, new OutlineDelegate(table, table->view)); }
	table->control = btrcQtControlNew(id, table->view);
	btrcQtControlOnDestroy(table->control, releaseTable, static_cast<Record*>(table));
	BtrcShimControl* control = table->control;
	QObject::connect(table->view->selectionModel(), &QItemSelectionModel::selectionChanged, table->view, [control] {
		Table* owner = tableOf(control);
		if (owner != nullptr && !owner->silent) { viewAction(control, BTRC_SHIM_EVENT_TABLE_SELECTION, 0); }
	});
	QObject::connect(table->view, &QAbstractItemView::activated, table->view, [control](const QModelIndex& index) { viewAction(control, BTRC_SHIM_EVENT_TABLE_ACTIVATED, index.row()); });
	QObject::connect(table->view->header(), &QHeaderView::sortIndicatorChanged, table->view, [control](int section, Qt::SortOrder order) {
		Table* owner = tableOf(control);
		if (owner != nullptr) { sortRequested(viewModel(owner), control, &owner->sort, section, order == Qt::AscendingOrder); }
	});
	return control;
}

void btrcShimTableAddColumn(BtrcShimControl* control, int column, const char* title, double width, unsigned int flags) {
	Table* table = tableOf(control);
	if (table == nullptr || table->columnIndex(column) >= 0) { return; }
	int section = (int)table->columns.size();
	ColumnStyle style = columnStyle(flags, width);
	table->rows->appendColumn({column, flags, nullptr}, textOf(title));
	QHeaderView* header = table->view->header();
	header->setSectionResizeMode(section, style.resizable ? QHeaderView::Interactive : QHeaderView::Fixed);
	if (style.width >= 0) { header->resizeSection(section, style.width); }
	enableSorting(viewModel(table), &table->sort, style.sortable);
	header->setSectionsClickable(table->sort.enabled);
	header->setSortIndicatorShown(table->sort.enabled);
}

void btrcShimTableSetRowCount(BtrcShimControl* control, int rows) {
	changeModelRows(viewModel(tableOf(control)), rows);
}

void btrcShimTableSetCell(BtrcShimControl* control, int row, int column, const char* text, const char* symbol, bool checked) {
	Table* table = tableOf(control);
	int at = modelCell(viewModel(table), row, column);
	if (at < 0) { return; }
	auto found = table->cells.find(row);
	if (found == table->cells.end()) { return; }
	RowCells& cells = found.value();
	table->wanted.remove(row);
	if (cells.cells.size() < table->columns.size()) { cells.cells.resize(table->columns.size()); }
	cells.cells[at] = {textOf(text), textOf(symbol), checked};
	table->rows->changed(row);
}

void btrcShimTableReloadRows(BtrcShimControl* control, int first, int count) {
	Table* table = tableOf(control);
	if (table != nullptr && count > 0) { table->discardRows({first, count}, false); }
}

void btrcShimTableSetOutline(BtrcShimControl* control, int row, int depth, bool expandable, bool expanded) {
	Table* table = tableOf(control);
	if (table == nullptr || !tableRow(table->rows->count, row)) { return; }
	Outline outline = rowOutline(depth, expandable, expanded);
	if (hasOutline(outline)) { table->outlines[row] = outline; }
	else { table->outlines.remove(row); }
	table->rows->changed(row);
}

void btrcShimTableSetSelection(BtrcShimControl* control, int first, int count, bool extend) {
	selectModelRows(viewModel(tableOf(control)), first, count, extend);
}

int btrcShimTableSelectedCount(BtrcShimControl* control) {
	Table* table = tableOf(control);
	if (table == nullptr) { return 0; }
	SelectedRows selection{table->view->selectionModel()->selection()};
	return selectedBefore(&selection, (int)selection.ranges.size(), table->rows->count);
}

int btrcShimTableSelected(BtrcShimControl* control, int index) {
	Table* table = tableOf(control);
	if (table == nullptr || index < 0) { return -1; }
	SelectedRows selection{table->view->selectionModel()->selection()};
	return selectedAt(&selection, (int)selection.ranges.size(), table->rows->count, index);
}

void btrcShimTableScrollToRow(BtrcShimControl* control, int row) {
	Table* table = tableOf(control);
	if (table != nullptr && tableRow(table->rows->count, row)) { table->view->scrollTo(table->rows->index(row, 0)); }
}

void btrcShimTableSetSort(BtrcShimControl* control, int column, bool ascending) {
	sortModelRows(viewModel(tableOf(control)), column, ascending);
}

/* Popovers: a frame with Qt::Popup next to the anchor's frame or a
 * rectangle of the window, closed by a click outside it as Qt closes any
 * popup. */

namespace {

class PopoverFrame;

struct Popover : Record {
	Popover() : Record(KIND_POPOVER) {}
	BtrcShimControl* control = nullptr;
	QPointer<PopoverFrame> frame;
	Host* host = nullptr;
	bool closing = false;
};

Popover* popoverOf(BtrcShimControl* control) { return recordOf<Popover>(control, KIND_POPOVER); }

class PopoverFrame : public QFrame {
public:
	explicit PopoverFrame(BtrcShimControl* owner) : QFrame(nullptr, Qt::Popup), control(owner) {
		setFrameShape(QFrame::StyledPanel);
		auto* layout = new QVBoxLayout(this);
		layout->setContentsMargins(6, 6, 6, 6);
	}
	BtrcShimControl* control;

protected:
	void hideEvent(QHideEvent* event) override {
		QFrame::hideEvent(event);
		Popover* popover = popoverOf(control);
		if (popover != nullptr && !popover->closing) { viewAction(control, BTRC_SHIM_EVENT_POPOVER_CLOSED, 1); }
	}
};

void releasePopover(void* state) {
	auto* popover = static_cast<Popover*>(static_cast<Record*>(state));
	popover->closing = true;
	hostRelease(popover->host);
	delete popover->frame.data();
	delete popover;
}

} // namespace

BtrcShimControl* btrcShimPopoverCreate(unsigned int id) {
	auto* popover = new Popover;
	popover->frame = new PopoverFrame(nullptr);
	popover->control = btrcQtControlNewPart(id, popover->frame);
	popover->frame->control = popover->control;
	btrcQtControlOnDestroy(popover->control, releasePopover, static_cast<Record*>(popover));
	popover->host = hostNew(popover->control, 0);
	popover->frame->layout()->addWidget(popover->host);
	return popover->control;
}

void btrcShimPopoverSetSize(BtrcShimControl* control, double width, double height) {
	Popover* popover = popoverOf(control);
	if (popover == nullptr) { return; }
	popover->host->natural = QSize((int)lround(width), (int)lround(height));
	popover->host->setFixedSize(popover->host->natural);
	popover->frame->adjustSize();
}

bool btrcShimPopoverShow(BtrcShimControl* control, BtrcShimControl* anchor, BtrcShimWindow* window, double x, double y, double width, double height, int edge) {
	Popover* popover = popoverOf(control);
	if (popover == nullptr) { return false; }
	BtrcShimWindow* owner = anchor != nullptr && !btrcQtControlClosed(anchor) ? btrcQtControlWindow(anchor) : window;
	if (!windowAlive(owner)) { return false; }
	QRect area;
	if (anchor != nullptr) {
		QWidget* widget = btrcQtControlWidget(anchor);
		area = QRect(widget->mapToGlobal(QPoint(0, 0)), widget->size());
	} else {
		area = QRect(owner->content->mapToGlobal(QPoint((int)lround(x), (int)lround(y))), QSize(qMax(1, (int)lround(width)), qMax(1, (int)lround(height))));
	}
	popover->closing = true;
	popover->frame->hide();
	popover->closing = false;
	if (popover->frame->parentWidget() != owner->window) { popover->frame->setParent(owner->window, Qt::Popup); }
	btrcQtControlSetWindow(control, owner);
	popover->frame->adjustSize();
	QSize size = popover->frame->sizeHint();
	PopupPoint at = placePopup(area.x(), area.y(), area.width(), area.height(), size.width(), size.height(),
			edge, QApplication::layoutDirection() == Qt::RightToLeft);
	popover->frame->move(at.x, at.y);
	popover->frame->show();
	return true;
}

void btrcShimPopoverClose(BtrcShimControl* control) {
	Popover* popover = popoverOf(control);
	if (popover == nullptr) { return; }
	popover->closing = true;
	popover->frame->hide();
	popover->closing = false;
}

/* Content dialogs: a QDialog modal to its window, the host over a button
 * box that orders the buttons as the platform does. Its content asks for
 * the room its controls take. */

namespace {

struct Dialog : Record {
	Dialog() : Record(KIND_DIALOG) {}
	BtrcShimControl* control = nullptr;
	BtrcShimWindow* window = nullptr;
	QPointer<QDialog> dialog;
	QDialogButtonBox* buttons = nullptr;
	Host* host = nullptr;
	int chosen = BTRC_SHIM_DIALOG_CLOSE;
	bool closing = false;
};

Dialog* dialogOf(BtrcShimControl* control) { return recordOf<Dialog>(control, KIND_DIALOG); }

void onDialogPlaced(Host* host) {
	Dialog* dialog = dialogOf(host->view);
	if (dialog == nullptr) { return; }
	host->natural = host->childrenRect().isEmpty() ? QSize(0, 0) : QSize(host->childrenRect().right() + 1, host->childrenRect().bottom() + 1);
	host->updateGeometry();
	dialog->dialog->adjustSize();
}

void releaseDialog(void* state) {
	auto* dialog = static_cast<Dialog*>(static_cast<Record*>(state));
	dialog->closing = true;
	hostRelease(dialog->host);
	delete dialog->dialog.data();
	delete dialog;
}

} // namespace

BtrcShimControl* btrcShimDialogCreate(BtrcShimWindow* window, unsigned int id, const char* title) {
	if (!windowAlive(window)) { return nullptr; }
	auto* dialog = new Dialog;
	dialog->window = window;
	dialog->dialog = new QDialog(window->window);
	dialog->dialog->setWindowTitle(textOf(title));
	dialog->dialog->setWindowModality(Qt::WindowModal);
	auto* layout = new QVBoxLayout(dialog->dialog);
	dialog->control = btrcQtControlNewPart(id, dialog->dialog);
	btrcQtControlSetWindow(dialog->control, window);
	btrcQtControlOnDestroy(dialog->control, releaseDialog, static_cast<Record*>(dialog));
	dialog->host = hostNew(dialog->control, 0);
	dialog->host->setMinimumWidth(320);
	layout->addWidget(dialog->host);
	dialog->buttons = new QDialogButtonBox(dialog->dialog);
	layout->addWidget(dialog->buttons);
	BtrcShimControl* control = dialog->control;
	QObject::connect(dialog->dialog, &QDialog::finished, dialog->dialog, [control] {
		Dialog* owner = dialogOf(control);
		if (owner == nullptr || owner->closing) { return; }
		viewAction(control, BTRC_SHIM_EVENT_DIALOG_CLOSED, owner->chosen);
	});
	return control;
}

void btrcShimDialogSetButtons(BtrcShimControl* control, const char* primary, const char* secondary, const char* close, int defaultButton) {
	Dialog* dialog = dialogOf(control);
	if (dialog == nullptr) { return; }
	dialog->buttons->clear();
	struct {
		const char* label;
		QDialogButtonBox::ButtonRole role;
		int button;
	} wanted[] = {
		{primary, QDialogButtonBox::AcceptRole, BTRC_SHIM_DIALOG_PRIMARY},
		{secondary, QDialogButtonBox::ActionRole, BTRC_SHIM_DIALOG_SECONDARY},
		{close, QDialogButtonBox::RejectRole, BTRC_SHIM_DIALOG_CLOSE},
	};
	for (const auto& each : wanted) {
		if (each.label == nullptr) { continue; }
		QPushButton* button = dialog->buttons->addButton(textOf(each.label), each.role);
		button->setDefault(each.button == defaultButton);
		button->setAutoDefault(each.button == defaultButton);
		int chosen = each.button;
		QObject::connect(button, &QPushButton::clicked, button, [control, chosen] {
			Dialog* owner = dialogOf(control);
			if (owner == nullptr) { return; }
			owner->chosen = chosen;
			owner->dialog->done(chosen == BTRC_SHIM_DIALOG_CLOSE ? QDialog::Rejected : QDialog::Accepted);
		});
	}
}

BtrcShimControl* btrcShimDialogContent(BtrcShimControl* control) {
	Dialog* dialog = dialogOf(control);
	return dialog == nullptr ? nullptr : dialog->host->control;
}

bool btrcShimDialogShow(BtrcShimControl* control) {
	Dialog* dialog = dialogOf(control);
	if (dialog == nullptr || !windowAlive(dialog->window)) { return false; }
	dialog->chosen = BTRC_SHIM_DIALOG_CLOSE;
	dialog->closing = false;
	dialog->dialog->open();
	return true;
}

void btrcShimDialogClose(BtrcShimControl* control) {
	Dialog* dialog = dialogOf(control);
	if (dialog == nullptr || !dialog->dialog->isVisible()) { return; }
	dialog->closing = true;
	dialog->dialog->reject();
}

/* Tab views: a QTabWidget, in document mode with closable tabs that move
 * by drag for documents. Each tab's content is a host. */

namespace {

struct Tabs : Record {
	Tabs() : Record(KIND_TABS) {}
	BtrcShimControl* control = nullptr;
	QTabWidget* widget = nullptr;
	QList<QPointer<Host>> hosts;
	bool silent = false;
};

Tabs* tabsOf(BtrcShimControl* control) { return recordOf<Tabs>(control, KIND_TABS); }

void reportTabHosts(Tabs* tabs) {
	if (tabs == nullptr) { return; }
	for (const QPointer<Host>& host : tabs->hosts) {
		if (host != nullptr) { host->reportFrame(); }
	}
}

bool resolveHostFrame(Host* host, QWidget*& reference, int& exposed) {
	Split* split = splitOf(host->view);
	if (split != nullptr) {
		reference = windowAlive(split->window) ? static_cast<QWidget*>(split->window->content) : nullptr;
		exposed = viewExposure(host->isVisible(), host->width(), host->height());
		return true;
	}
	Tabs* tabs = tabsOf(host->view);
	if (tabs != nullptr) {
		reference = tabs->widget;
		exposed = viewExposure(tabs->widget->currentWidget() == host && host->isVisible(), host->width(), host->height());
		return true;
	}
	return false;
}

void reportSiblingHosts(Host* host) {
	Split* split = splitOf(host->view);
	if (split != nullptr) {
		for (const QPointer<Host>& sibling : split->hosts) {
			if (sibling != nullptr && sibling.data() != host) { sibling->reportFrame(); }
		}
		return;
	}
	Tabs* tabs = tabsOf(host->view);
	if (tabs != nullptr) {
		for (const QPointer<Host>& sibling : tabs->hosts) {
			if (sibling != nullptr && sibling.data() != host) { sibling->reportFrame(); }
		}
	}
}

Host* tabHost(Tabs* tabs, int number) {
	for (const QPointer<Host>& host : tabs->hosts) {
		if (host != nullptr && host->index == number) { return host.data(); }
	}
	return nullptr;
}

Host* hostAt(Tabs* tabs, int position) { return static_cast<Host*>(tabs->widget->widget(position)); }

void releaseTabs(void* state) {
	auto* tabs = static_cast<Tabs*>(static_cast<Record*>(state));
	tabs->silent = true;
	for (const QPointer<Host>& host : tabs->hosts) { hostRelease(host.data()); }
	delete tabs;
}

} // namespace

BtrcShimControl* btrcShimTabsCreate(unsigned int id, int style) {
	auto* tabs = new Tabs;
	tabs->widget = new QTabWidget;
	if (style != BTRC_SHIM_TABS_PAGES) {
		tabs->widget->setDocumentMode(true);
		tabs->widget->setTabsClosable(true);
		tabs->widget->setMovable(true);
	}
	tabs->control = btrcQtControlNew(id, tabs->widget);
	btrcQtControlOnDestroy(tabs->control, releaseTabs, static_cast<Record*>(tabs));
	BtrcShimControl* control = tabs->control;
	QObject::connect(tabs->widget, &QTabWidget::currentChanged, tabs->widget, [control](int position) {
		Tabs* owner = tabsOf(control);
		if (owner == nullptr) { return; }
		reportTabHosts(owner);
		if (owner->silent || position < 0) { return; }
		viewAction(control, BTRC_SHIM_EVENT_TAB_SELECTED, hostAt(owner, position)->index);
	});
	QObject::connect(tabs->widget, &QTabWidget::tabCloseRequested, tabs->widget, [control](int position) {
		Tabs* owner = tabsOf(control);
		if (owner != nullptr) { viewAction(control, BTRC_SHIM_EVENT_TAB_CLOSE_REQUESTED, hostAt(owner, position)->index); }
	});
	QObject::connect(tabs->widget->tabBar(), &QTabBar::tabMoved, tabs->widget, [control](int from, int to) {
		Tabs* owner = tabsOf(control);
		(void)from;
		if (owner != nullptr) { tabMoved(control, hostAt(owner, to)->index, to); }
	});
	return control;
}

BtrcShimControl* btrcShimTabsInsert(BtrcShimControl* control, int index, int number, const char* label, const char* symbol, bool closable) {
	Tabs* tabs = tabsOf(control);
	if (tabs == nullptr || tabHost(tabs, number) != nullptr) { return nullptr; }
	Host* host = hostNew(control, number);
	tabs->hosts.append(host);
	tabs->silent = true;
	int position = tabs->widget->insertTab(tabPosition(index, tabs->widget->count()), host, iconOf(symbol), textOf(label));
	if (!closable && tabs->widget->tabsClosable()) {
		/* The close button is on whichever side the style puts it. */
		auto side = (QTabBar::ButtonPosition)tabs->widget->style()->styleHint(QStyle::SH_TabBar_CloseButtonPosition, nullptr, tabs->widget->tabBar());
		tabs->widget->tabBar()->setTabButton(position, side, nullptr);
	}
	tabs->silent = false;
	reportTabHosts(tabs);
	return host->control;
}

void btrcShimTabsRemove(BtrcShimControl* control, int number) {
	Tabs* tabs = tabsOf(control);
	Host* host = tabs == nullptr ? nullptr : tabHost(tabs, number);
	if (host == nullptr) { return; }
	tabs->silent = true;
	tabs->widget->removeTab(tabs->widget->indexOf(host));
	tabs->silent = false;
	tabs->hosts.removeAll(QPointer<Host>(host));
	hostRelease(host);
	delete host;
	reportTabHosts(tabs);
}

void btrcShimTabsSelect(BtrcShimControl* control, int number) {
	Tabs* tabs = tabsOf(control);
	Host* host = tabs == nullptr ? nullptr : tabHost(tabs, number);
	if (host == nullptr) { return; }
	tabs->silent = true;
	tabs->widget->setCurrentWidget(host);
	tabs->silent = false;
	reportTabHosts(tabs);
}

void btrcShimTabsSetLabel(BtrcShimControl* control, int number, const char* label) {
	Tabs* tabs = tabsOf(control);
	Host* host = tabs == nullptr ? nullptr : tabHost(tabs, number);
	if (host != nullptr) { tabs->widget->setTabText(tabs->widget->indexOf(host), textOf(label)); }
}

void btrcShimTabsSetAddButton(BtrcShimControl* control, bool shown) {
	Tabs* tabs = tabsOf(control);
	if (tabs == nullptr) { return; }
	QWidget* corner = tabs->widget->cornerWidget(Qt::TopRightCorner);
	if (shown && corner == nullptr) {
		auto* add = new QToolButton(tabs->widget);
		QIcon icon = QIcon::fromTheme(QStringLiteral("tab-new"), iconOf("add"));
		add->setIcon(icon);
		add->setAutoRaise(true);
		add->setToolTip(QStringLiteral("New Tab"));
		QObject::connect(add, &QToolButton::clicked, add, [control] { viewAction(control, BTRC_SHIM_EVENT_TAB_ADD_REQUESTED, 0); });
		tabs->widget->setCornerWidget(add, Qt::TopRightCorner);
		add->show();
	} else if (!shown && corner != nullptr) {
		tabs->widget->setCornerWidget(nullptr, Qt::TopRightCorner);
		delete corner;
	}
}

/* Backdrops: Qt Widgets asks the compositor for no material. */

bool btrcShimWindowSetBackdrop(BtrcShimWindow* window, int kind) {
	(void)window;
	return kind == BTRC_SHIM_BACKDROP_NONE;
}

const char* btrcShimBackdropLimitation(void) { return "Qt Widgets has no system backdrop material: a Wayland compositor offers clients none to request"; }

#define BTRC_QT_ENTRY(type, function, member, parameters, arguments) .member = function,
#define BTRC_QT_VOID_ENTRY(function, member, parameters, arguments) .member = function,
const BtrcShimHostFamily btrcQtHostFamily = {.size = sizeof(BtrcShimHostFamily), BTRC_SHIM_HOST(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
const BtrcShimToolbarFamily btrcQtToolbarFamily = {.size = sizeof(BtrcShimToolbarFamily), BTRC_SHIM_TOOLBAR(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
const BtrcShimToolbarSearchFamily btrcQtToolbarSearchFamily = {.size = sizeof(BtrcShimToolbarSearchFamily), BTRC_SHIM_TOOLBAR_SEARCH(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
const BtrcShimToolbarFocusFamily btrcQtToolbarFocusFamily = {.size = sizeof(BtrcShimToolbarFocusFamily), BTRC_SHIM_TOOLBAR_FOCUS(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
const BtrcShimSplitFamily btrcQtSplitFamily = {.size = sizeof(BtrcShimSplitFamily), BTRC_SHIM_SPLIT(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
const BtrcShimTableFamily btrcQtTableFamily = {.size = sizeof(BtrcShimTableFamily), BTRC_SHIM_TABLE(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
const BtrcShimPopoverFamily btrcQtPopoverFamily = {.size = sizeof(BtrcShimPopoverFamily), BTRC_SHIM_POPOVER(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
const BtrcShimDialogFamily btrcQtDialogFamily = {.size = sizeof(BtrcShimDialogFamily), BTRC_SHIM_DIALOG(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
const BtrcShimTabsFamily btrcQtTabsFamily = {.size = sizeof(BtrcShimTabsFamily), BTRC_SHIM_TABS(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
const BtrcShimBackdropFamily btrcQtBackdropFamily = {.size = sizeof(BtrcShimBackdropFamily), BTRC_SHIM_BACKDROP(BTRC_QT_ENTRY, BTRC_QT_VOID_ENTRY)};
