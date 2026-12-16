/* The GTK toolkit's composite views (ShimViews.h) as GNOME draws them: the
 * toolbar's items in the header bar, split views as libadwaita overlay
 * split views, tables as GtkColumnView, popovers, AdwAlertDialog for
 * content dialogs, and AdwTabView or AdwViewStack for tab views.
 *
 * Every view is a control (Controls.c) whose state is one of the records
 * below; each record starts with its kind, so a function handed another
 * control does nothing. A host is a canvas (Canvas.c) like a window's
 * content, in a record of its own that names the view it belongs to. */
#include "Gtk.h"
#include "../SymbolNames.h"
struct Host;
struct Split;
struct SplitRows;
struct ToolSpan;
static struct ToolSpan nativeTools(void* items);
static void nativeToolSignal(GtkWidget* widget, BtrcShimControl* control, int item, int kind);
static GtkWidget* nativeToolGap(void) { return gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0); }
static GtkWidget* nativeToolSeparator(void) { return gtk_separator_new(GTK_ORIENTATION_VERTICAL); }
struct Popover;
struct PopupArea;
struct Dialog;
static bool windowAlive(BtrcShimWindow* window);
static GtkWidget* ownerContent(BtrcShimWindow* window) { return window->content; }
static GtkWidget* ownerWidget(BtrcShimWindow* window) { return window->window; }
static void watchPopover(struct Popover* popover);
static void listenPopover(struct Popover* popover);
static bool anchorBounds(BtrcShimControl* anchor, GtkWidget* content, struct PopupArea* area);
static bool rightToLeft(GtkWidget* widget) { return gtk_widget_get_direction(widget) == GTK_TEXT_DIR_RTL; }
static void pointPopover(void* widget, int x, int y, int width, int height, int side);
static void watchDialog(struct Dialog* dialog);
static void attachDialog(struct Dialog* dialog);
static int suggestedAppearance(void) { return ADW_RESPONSE_SUGGESTED; }
static void disconnectAlert(void* widget, BtrcShimControl* control) { g_signal_handlers_disconnect_by_data(widget, control); }
static void redrawWindow(BtrcShimWindow* window);
static void nativeSidebarWidths(void* sidebar, double minimum, double maximum, double fraction);
static void nativeNavigationList(struct Split* split);
static void* nativeNavigationRow(int item, int depth, const char* label, const char* symbol);
static struct SplitRows nativeSplitRows(void* items);
static struct Host* hostNew(BtrcShimControl* view, int index);
static void reportHostFrame(struct Host* host);
static void setAccessibleLabel(GtkWidget* widget, const char* label) {
	gtk_accessible_update_property(GTK_ACCESSIBLE(widget), GTK_ACCESSIBLE_PROPERTY_LABEL, label, -1);
}
struct Table;
struct ViewModel;
static struct ViewModel viewModel(struct Table* table);
static void* nativeSelection(struct Table* table);
static void nativeScrollRow(struct Table* table, unsigned int row);
static void settleWindow(BtrcShimWindow* window);
struct RowChange;
struct TableSelection;
static void nativeChangeRows(struct Table* table, struct RowChange change);
static void nativeSelectRows(struct Table* table, struct TableSelection selection);
static void nativeSortRows(struct Table* table, int section, bool ascending);
struct TableRows;
static unsigned int queueVisibleRows(struct Table* table);
static struct TableRows* tableCache(struct Table* table);
static void sendViewEvent(BtrcShimControl* view, BtrcShimEvent* event, const char* text) { btrcGtkControlPushEvent(view, event, text); }
#include "GtkViewsPolicy.generated.h"

static bool windowAlive(BtrcShimWindow* window) { return window != NULL && btrcGtkWindowWithId(window->id) == window; }

/* Hosts. */

static bool resolveHostFrame(Host* host, int width, int height, GtkWidget** reference, int* exposed);
static void reportSiblingHosts(Host* host);

static void reportHostFrameSize(Host* host, int width, int height) {
	if (host == NULL || host->canvas == NULL || host->view == NULL || btrcGtkControlWindow(host->view) == NULL) { return; }
	GtkWidget* reference = NULL;
	int exposed = 0;
	double originX = 0.0;
	double originY = 0.0;
	if (resolveHostFrame(host, width, height, &reference, &exposed) && exposed == 1 && reference != NULL) {
		graphene_point_t zero = GRAPHENE_POINT_INIT(0.0f, 0.0f);
		graphene_point_t point = GRAPHENE_POINT_INIT(0.0f, 0.0f);
		if (gtk_widget_compute_point(host->canvas, reference, &zero, &point)) {
			originX = (double)point.x;
			originY = (double)point.y;
		} else {
			exposed = -1;
		}
	}
	if (reportViewFrame(host->view, host->index, &host->frame, width, height, originX, originY, exposed, false)) {
		onSplitHostResized(host);
	}
}

static void reportHostFrame(Host* host) {
	if (host == NULL || host->canvas == NULL) { return; }
	reportHostFrameSize(host, gtk_widget_get_width(host->canvas), gtk_widget_get_height(host->canvas));
}

static void onHostResized(GtkWidget* canvas, int width, int height, gpointer data) {
	Host* host = data;
	(void)canvas;
	reportHostFrameSize(host, width, height);
	reportSiblingHosts(host);
}

static void onHostVisibility(GtkWidget* canvas, gpointer data) {
	(void)canvas;
	Host* host = data;
	reportHostFrame(host);
	reportSiblingHosts(host);
}

static void releaseHost(void* state) {
	Host* host = state;
	g_signal_handlers_disconnect_by_data(host->canvas, host);
	g_free(host);
}

static Host* hostNew(BtrcShimControl* view, int index) {
	Host* host = g_new0(Host, 1);
	host->kind = KIND_HOST;
	host->view = view;
	host->index = index;
	host->canvas = btrcGtkCanvasNew();
	host->control = btrcGtkControlNewPart(btrcGtkControlId(view), host->canvas);
	if (host->control == NULL) {
		g_free(host);
		return NULL;
	}
	btrcGtkControlOnDestroy(host->control, releaseHost, host);
	g_signal_connect(host->canvas, "resized", G_CALLBACK(onHostResized), host);
	g_signal_connect(host->canvas, "map", G_CALLBACK(onHostVisibility), host);
	g_signal_connect(host->canvas, "unmap", G_CALLBACK(onHostVisibility), host);
	return host;
}

static void redrawWindow(BtrcShimWindow* window) {
	if (windowAlive(window)) { gtk_widget_queue_draw(window->content); }
}

/* The toolbar: GNOME puts a window's commands in its header bar, so the
 * items go there, at its start, and after a flexible space at its end. The
 * header bar is outside the content, which keeps all of its height. */

static void releaseToolbar(void* state) {
	Toolbar* toolbar = state;
	if (windowAlive(toolbar->window)) {
		adw_header_bar_remove(ADW_HEADER_BAR(toolbar->window->header), toolbar->start);
		adw_header_bar_remove(ADW_HEADER_BAR(toolbar->window->header), toolbar->end);
	}
	g_object_unref(toolbar->end);
	g_array_unref(toolbar->items);
	g_free(toolbar);
}

BtrcShimControl* btrcShimToolbarCreate(BtrcShimWindow* window, unsigned int id) {
	if (!windowAlive(window)) { return NULL; }
	Toolbar* toolbar = g_new0(Toolbar, 1);
	toolbar->kind = KIND_TOOLBAR;
	toolbar->window = window;
	toolbar->items = g_array_new(FALSE, TRUE, sizeof(ToolItem));
	toolbar->start = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
	toolbar->end = g_object_ref_sink(gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6));
	toolbar->control = btrcGtkControlNewPart(id, toolbar->start);
	if (toolbar->control == NULL) {
		g_object_unref(toolbar->end);
		g_array_unref(toolbar->items);
		g_free(toolbar);
		return NULL;
	}
	btrcGtkControlSetWindow(toolbar->control, window);
	btrcGtkControlOnDestroy(toolbar->control, releaseToolbar, toolbar);
	adw_header_bar_pack_start(ADW_HEADER_BAR(window->header), toolbar->start);
	adw_header_bar_pack_end(ADW_HEADER_BAR(window->header), toolbar->end);
	return toolbar->control;
}

static ToolSpan nativeTools(void* items) {
	GArray* entries = items;
	return (ToolSpan){(ToolItem*)entries->data, (int)entries->len};
}

static void onToolClicked(GtkButton* button, gpointer data) {
	BtrcShimControl* control = data;
	viewAction(control, BTRC_SHIM_EVENT_TOOLBAR_ITEM, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(button), "btrc-item")));
}

static void onToolToggled(GtkToggleButton* button, gpointer data) {
	Toolbar* toolbar = toolbarOf(data);
	if (toolbar == NULL || toolbar->silent) { return; }
	bool on = gtk_toggle_button_get_active(button);
	viewToggle(data, BTRC_SHIM_EVENT_TOOLBAR_TOGGLE, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(button), "btrc-item")), on);
}

static void onToolSearch(GtkEditable* entry, gpointer data) {
	Toolbar* toolbar = toolbarOf(data);
	if (toolbar == NULL || toolbar->silent) { return; }
	viewSearch(data, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(entry), "btrc-item")), gtk_editable_get_text(GTK_EDITABLE(entry)));
}

static void nativeToolSignal(GtkWidget* widget, BtrcShimControl* control, int item, int kind) {
	g_object_set_data(G_OBJECT(widget), "btrc-item", GINT_TO_POINTER(item));
	switch (kind) {
	case VIEW_BUTTON: g_signal_connect(widget, "clicked", G_CALLBACK(onToolClicked), control); break;
	case VIEW_TOGGLE: g_signal_connect(widget, "toggled", G_CALLBACK(onToolToggled), control); break;
	case VIEW_SEARCH: g_signal_connect(widget, "changed", G_CALLBACK(onToolSearch), control); break;
	}
}

/* Split views: libadwaita's overlay split view, the sidebar at the start
 * and, with three panes, a second one inside it whose sidebar is the
 * inspector at the end. Each sidebar takes a share of the width between
 * its minimum and maximum, and hides when collapsed. libadwaita's split
 * views have no divider to drag, so a pane's width changes with the
 * window's. The split fills the window's content below its controls. */

static void onSidebarShown(GObject* object, GParamSpec* property, gpointer data) {
	Split* split = splitOf(data);
	(void)property;
	if (split == NULL) { return; }
	reportSplitHosts(split, NULL);
	if (split->silent) { return; }
	int pane = object == G_OBJECT(split->outer) ? 0 : 2;
	bool collapsed = !adw_overlay_split_view_get_show_sidebar(ADW_OVERLAY_SPLIT_VIEW(object));
	viewToggle(split->control, BTRC_SHIM_EVENT_SPLIT_COLLAPSED, pane, collapsed);
}

static void releaseSplit(void* state) {
	Split* split = state;
	if (windowAlive(split->window)) { btrcGtkCanvasSetBase(split->window->content, NULL, NULL); }
	for (int pane = 0; pane < 3; pane++) { hostFree(split->hosts[pane]); }
	g_ptr_array_unref(split->canvases);
	if (split->items != NULL) { g_array_unref(split->items); }
	g_free(split);
}

static GtkWidget* splitViewNew(GtkPackType position) {
	GtkWidget* view = adw_overlay_split_view_new();
	adw_overlay_split_view_set_sidebar_position(ADW_OVERLAY_SPLIT_VIEW(view), position);
	adw_overlay_split_view_set_enable_show_gesture(ADW_OVERLAY_SPLIT_VIEW(view), FALSE);
	adw_overlay_split_view_set_enable_hide_gesture(ADW_OVERLAY_SPLIT_VIEW(view), FALSE);
	return view;
}

BtrcShimControl* btrcShimSplitCreate(BtrcShimWindow* window, unsigned int id, int panes) {
	if (!windowAlive(window) || panes < 2 || panes > 3) { return NULL; }
	Split* split = g_new0(Split, 1);
	split->kind = KIND_SPLIT;
	split->window = window;
	split->panes = panes;
	split->canvases = g_ptr_array_new();
	split->outer = splitViewNew(GTK_PACK_START);
	split->control = btrcGtkControlNewPart(id, split->outer);
	if (split->control == NULL) {
		g_ptr_array_unref(split->canvases);
		g_free(split);
		return NULL;
	}
	btrcGtkControlSetWindow(split->control, window);
	btrcGtkControlOnDestroy(split->control, releaseSplit, split);
	for (int pane = 0; pane < panes; pane++) {
		split->hosts[pane] = hostNew(split->control, pane);
		if (split->hosts[pane] == NULL) {
			btrcShimControlDestroy(split->control);
			return NULL;
		}
		g_ptr_array_add(split->canvases, split->hosts[pane]->canvas);
	}
	adw_overlay_split_view_set_sidebar(ADW_OVERLAY_SPLIT_VIEW(split->outer), split->hosts[0]->canvas);
	if (panes == 3) {
		split->inner = splitViewNew(GTK_PACK_END);
		adw_overlay_split_view_set_sidebar(ADW_OVERLAY_SPLIT_VIEW(split->inner), split->hosts[2]->canvas);
		adw_overlay_split_view_set_content(ADW_OVERLAY_SPLIT_VIEW(split->inner), split->hosts[1]->canvas);
		adw_overlay_split_view_set_content(ADW_OVERLAY_SPLIT_VIEW(split->outer), split->inner);
		g_signal_connect(split->inner, "notify::show-sidebar", G_CALLBACK(onSidebarShown), split->control);
	} else {
		adw_overlay_split_view_set_content(ADW_OVERLAY_SPLIT_VIEW(split->outer), split->hosts[1]->canvas);
	}
	g_signal_connect(split->outer, "notify::show-sidebar", G_CALLBACK(onSidebarShown), split->control);
	btrcGtkCanvasSetBase(window->content, split->outer, split->canvases);
	return split->control;
}

static void nativeSidebarWidths(void* sidebar, double minimum, double maximum, double fraction) {
	AdwOverlaySplitView* view = ADW_OVERLAY_SPLIT_VIEW(sidebar);
	adw_overlay_split_view_set_sidebar_width_unit(view, ADW_LENGTH_UNIT_PX);
	adw_overlay_split_view_set_min_sidebar_width(view, minimum);
	adw_overlay_split_view_set_max_sidebar_width(view, maximum);
	if (fraction > 0.0) { adw_overlay_split_view_set_sidebar_width_fraction(view, fraction); }
}

static void onSplitRow(GtkListBox* list, GtkListBoxRow* row, gpointer data) {
	Split* split = splitOf(data);
	(void)list;
	if (split == NULL || split->silent || row == NULL) { return; }
	viewAction(split->control, BTRC_SHIM_EVENT_SPLIT_ITEM, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(row), "btrc-item")));
}

/* The sidebar becomes GNOME's navigation sidebar: a list whose rows are
 * indented under their parents. */
static void nativeNavigationList(Split* split) {
	split->items = g_array_new(FALSE, TRUE, sizeof(SplitItem));
	split->list = gtk_list_box_new();
	gtk_widget_add_css_class(split->list, "navigation-sidebar");
	gtk_list_box_set_selection_mode(GTK_LIST_BOX(split->list), GTK_SELECTION_SINGLE);
	g_signal_connect(split->list, "row-selected", G_CALLBACK(onSplitRow), split->control);
	split->scroller = gtk_scrolled_window_new();
	gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(split->scroller), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
	gtk_scrolled_window_set_child(GTK_SCROLLED_WINDOW(split->scroller), split->list);
	adw_overlay_split_view_set_sidebar(ADW_OVERLAY_SPLIT_VIEW(split->outer), split->scroller);
}

static SplitRows nativeSplitRows(void* items) {
	GArray* rows = items;
	return (SplitRows){(const SplitItem*)rows->data, rows->len};
}

static void* nativeNavigationRow(int item, int depth, const char* label, const char* symbol) {
	GtkWidget* box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
	gtk_widget_set_margin_start(box, 12 * depth);
	char* icon = iconName(symbol);
	if (icon != NULL) { gtk_box_append(GTK_BOX(box), gtk_image_new_from_icon_name(icon)); }
	g_free(icon);
	GtkWidget* text = gtk_label_new(textOf(label));
	gtk_label_set_xalign(GTK_LABEL(text), 0.0f);
	gtk_label_set_ellipsize(GTK_LABEL(text), PANGO_ELLIPSIZE_END);
	gtk_box_append(GTK_BOX(box), text);
	GtkWidget* row = gtk_list_box_row_new();
	gtk_list_box_row_set_child(GTK_LIST_BOX_ROW(row), box);
	g_object_set_data(G_OBJECT(row), "btrc-item", GINT_TO_POINTER(item));
	return row;
}

/* Tables: a GtkColumnView over a list of row numbers. The rows' cells are
 * BTRC's: a row bound without them is asked for with TABLE_VISIBLE, and
 * the cells BTRC hands back update the rows bound to them. */

#define BTRC_GTK_TYPE_ROW (btrc_gtk_row_get_type())
G_DECLARE_FINAL_TYPE(BtrcGtkRow, btrc_gtk_row, BTRC_GTK, ROW, GObject)
#define BTRC_GTK_TYPE_ROWS (btrc_gtk_rows_get_type())
G_DECLARE_FINAL_TYPE(BtrcGtkRows, btrc_gtk_rows, BTRC_GTK, ROWS, GObject)

struct _BtrcGtkRow {
	GObject parent;
	guint index;
};

G_DEFINE_FINAL_TYPE(BtrcGtkRow, btrc_gtk_row, G_TYPE_OBJECT)

static void btrc_gtk_row_class_init(BtrcGtkRowClass* class) { (void)class; }

static void btrc_gtk_row_init(BtrcGtkRow* row) { (void)row; }

struct _BtrcGtkRows {
	GObject parent;
	guint count;
};

static GType btrcGtkRowsItemType(GListModel* model) {
	(void)model;
	return BTRC_GTK_TYPE_ROW;
}

static guint btrcGtkRowsCount(GListModel* model) { return BTRC_GTK_ROWS(model)->count; }

static gpointer btrcGtkRowsItem(GListModel* model, guint position) {
	if (position >= BTRC_GTK_ROWS(model)->count) { return NULL; }
	BtrcGtkRow* row = g_object_new(BTRC_GTK_TYPE_ROW, NULL);
	row->index = position;
	return row;
}

static void btrcGtkRowsModelInit(GListModelInterface* interface) {
	interface->get_item_type = btrcGtkRowsItemType;
	interface->get_n_items = btrcGtkRowsCount;
	interface->get_item = btrcGtkRowsItem;
}

G_DEFINE_FINAL_TYPE_WITH_CODE(BtrcGtkRows, btrc_gtk_rows, G_TYPE_OBJECT, G_IMPLEMENT_INTERFACE(G_TYPE_LIST_MODEL, btrcGtkRowsModelInit))

static void btrc_gtk_rows_class_init(BtrcGtkRowsClass* class) { (void)class; }

static void btrc_gtk_rows_init(BtrcGtkRows* rows) { (void)rows; }

typedef struct Table {
	int kind;
	BtrcShimControl* control;
	bool outline;
	GtkWidget* scroller;
	GtkWidget* view;
	BtrcGtkRows* rows;
	GtkSelectionModel* selection;
	GArray* columns;
	TableRows cache;
	bool silent;
} Table;

static void* nativeSelection(Table* table) { return table->selection; }

static void nativeScrollRow(Table* table, unsigned int row) {
	gtk_column_view_scroll_to(GTK_COLUMN_VIEW(table->view), row, NULL, GTK_LIST_SCROLL_NONE, NULL);
}

static TableRows* tableCache(Table* table) { return &table->cache; }

static ColumnSpan tableColumns(Table* table) {
	return (ColumnSpan){(const Column*)table->columns->data, (int)table->columns->len};
}

static ViewModel viewModel(Table* table) {
	if (table == NULL) { return (ViewModel){0}; }
	return (ViewModel){table, tableColumns(table), (int)table->rows->count, &table->silent};
}

static void nativeChangeRows(Table* table, RowChange change) {
	if (change.removed) {
		GHashTableIter iterator;
		gpointer key = NULL;
		g_hash_table_iter_init(&iterator, table->cache.cells);
		while (g_hash_table_iter_next(&iterator, &key, NULL)) {
			if (GPOINTER_TO_INT(key) >= change.first) { g_hash_table_iter_remove(&iterator); }
		}
		forgetRows(&table->cache, (guint)change.first, (guint)change.removed);
	}
	table->rows->count = (guint)(change.first + change.added);
	g_list_model_items_changed(G_LIST_MODEL(table->rows), (guint)change.first, (guint)change.removed, (guint)change.added);
}

static void nativeSelectRows(Table* table, TableSelection selection) {
	setTableSelection(table->selection, selection);
}

static void nativeSortRows(Table* table, int section, bool ascending) {
	GtkColumnViewColumn* column = section < 0 ? NULL : g_array_index(table->columns, Column, section).view;
	gtk_column_view_sort_by_column(GTK_COLUMN_VIEW(table->view), column, ascending ? GTK_SORT_ASCENDING : GTK_SORT_DESCENDING);
}

static int columnIndex(Table* table, int column) { return viewColumn(tableColumns(table), column); }

static gboolean askForRows(gpointer data) {
	Table* table = data;
	table->cache.asking = 0;
	requestRowsInView(table->control, table);
	return G_SOURCE_REMOVE;
}

static unsigned int queueVisibleRows(Table* table) { return g_idle_add(askForRows, table); }

static void onExpander(GtkButton* button, gpointer data) {
	CellView* view = data;
	Table* table = view->table;
	RowCells* row = rowCells(&table->cache, view->row, false);
	(void)button;
	if (row != NULL) { expandRow(table->control, view->row, row->outline); }
}

static void onCheck(GtkCheckButton* button, gpointer data) {
	CellView* view = data;
	if (view->binding || view->row < 0) { return; }
	Table* table = view->table;
	bool on = gtk_check_button_get_active(button);
	changeCheck(table->control, view->row, view->column, on);
}

static void onEdited(GObject* label, GParamSpec* property, gpointer data) {
	CellView* view = data;
	(void)property;
	if (view->binding || view->row < 0 || gtk_editable_label_get_editing(GTK_EDITABLE_LABEL(label))) { return; }
	const char* text = gtk_editable_get_text(GTK_EDITABLE(label));
	Table* table = view->table;
	RowCells* row = rowCells(&table->cache, view->row, false);
	if (viewCellEdited(row, view->at, text)) { editCell(table->control, view->row, view->column, text); }
}

static void setupCell(GtkSignalListItemFactory* factory, GtkListItem* item, gpointer data) {
	Table* table = g_object_get_data(G_OBJECT(factory), "btrc-table");
	CellView* view = g_new0(CellView, 1);
	view->table = table;
	view->column = GPOINTER_TO_INT(data);
	view->row = -1;
	int at = columnIndex(table, view->column);
	view->at = at;
	ColumnStyle style = columnStyle(at >= 0 ? g_array_index(table->columns, Column, at).flags : 0u, 0.0);
	view->box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
	if (table->outline && at == 0) {
		view->expander = gtk_button_new_from_icon_name("pan-end-symbolic");
		gtk_widget_add_css_class(view->expander, "flat");
		gtk_widget_set_focusable(view->expander, FALSE);
		g_signal_connect(view->expander, "clicked", G_CALLBACK(onExpander), view);
		gtk_box_append(GTK_BOX(view->box), view->expander);
	}
	if (style.checkBox) {
		view->check = gtk_check_button_new();
		g_signal_connect(view->check, "toggled", G_CALLBACK(onCheck), view);
		gtk_box_append(GTK_BOX(view->box), view->check);
	}
	view->image = gtk_image_new();
	gtk_widget_set_visible(view->image, FALSE);
	gtk_box_append(GTK_BOX(view->box), view->image);
	view->editable = style.editable;
	if (view->editable) {
		view->text = gtk_editable_label_new("");
		g_signal_connect(view->text, "notify::editing", G_CALLBACK(onEdited), view);
	} else {
		view->text = gtk_label_new("");
		gtk_label_set_xalign(GTK_LABEL(view->text), 0.0f);
		gtk_label_set_ellipsize(GTK_LABEL(view->text), PANGO_ELLIPSIZE_END);
	}
	gtk_widget_set_hexpand(view->text, TRUE);
	gtk_box_append(GTK_BOX(view->box), view->text);
	g_object_set_data_full(G_OBJECT(view->box), "btrc-cell", view, g_free);
	gtk_list_item_set_child(item, view->box);
}

static void bindCell(GtkSignalListItemFactory* factory, GtkListItem* item, gpointer data) {
	(void)factory;
	(void)data;
	CellView* view = g_object_get_data(G_OBJECT(gtk_list_item_get_child(item)), "btrc-cell");
	bindViewCell(view, (int)BTRC_GTK_ROW(gtk_list_item_get_item(item))->index);
}

static void unbindCell(GtkSignalListItemFactory* factory, GtkListItem* item, gpointer data) {
	(void)factory;
	(void)data;
	CellView* view = g_object_get_data(G_OBJECT(gtk_list_item_get_child(item)), "btrc-cell");
	Table* table = view->table;
	unbindViewCell(&table->cache, view);
}

static void onTableSelection(GtkSelectionModel* model, guint position, guint count, gpointer data) {
	Table* table = tableOf(data);
	(void)model;
	(void)position;
	(void)count;
	if (table != NULL && !table->silent) { viewAction(table->control, BTRC_SHIM_EVENT_TABLE_SELECTION, 0); }
}

static void onTableActivated(GtkColumnView* view, guint position, gpointer data) {
	(void)view;
	viewAction(data, BTRC_SHIM_EVENT_TABLE_ACTIVATED, (int)position);
}

static void onTableSorted(GtkSorter* sorter, GtkSorterChange change, gpointer data) {
	Table* table = tableOf(data);
	(void)change;
	if (table == NULL || table->silent) { return; }
	GtkColumnViewColumn* primary = gtk_column_view_sorter_get_primary_sort_column(GTK_COLUMN_VIEW_SORTER(sorter));
	const Column* column = sortedColumn(tableColumns(table), primary);
	if (column == NULL) { return; }
	bool ascending = gtk_column_view_sorter_get_primary_sort_order(GTK_COLUMN_VIEW_SORTER(sorter)) == GTK_SORT_ASCENDING;
	tableSort(table->control, column, ascending);
}

static int keepOrder(gconstpointer first, gconstpointer second, gpointer data) {
	(void)first;
	(void)second;
	(void)data;
	return GTK_ORDERING_EQUAL;
}

static void releaseTable(void* state) {
	Table* table = state;
	if (table->cache.asking != 0) { g_source_remove(table->cache.asking); }
	g_signal_handlers_disconnect_by_data(table->selection, table->control);
	g_signal_handlers_disconnect_by_data(gtk_column_view_get_sorter(GTK_COLUMN_VIEW(table->view)), table->control);
	g_signal_handlers_disconnect_by_data(table->view, table->control);
	gtk_column_view_set_model(GTK_COLUMN_VIEW(table->view), NULL);
	g_object_unref(table->selection);
	g_object_unref(table->rows);
	g_array_unref(table->columns);
	freeTableRows(&table->cache);
	g_free(table);
}

BtrcShimControl* btrcShimTableCreate(unsigned int id, bool outline) {
	Table* table = g_new0(Table, 1);
	table->kind = KIND_TABLE;
	table->outline = outline;
	table->rows = g_object_new(BTRC_GTK_TYPE_ROWS, NULL);
	table->selection = GTK_SELECTION_MODEL(gtk_multi_selection_new(G_LIST_MODEL(g_object_ref(table->rows))));
	table->columns = g_array_new(FALSE, TRUE, sizeof(Column));
	initTableRows(&table->cache, g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, freeRowCells),
	              g_hash_table_new(g_direct_hash, g_direct_equal));
	table->view = gtk_column_view_new(GTK_SELECTION_MODEL(g_object_ref(table->selection)));
	gtk_column_view_set_show_column_separators(GTK_COLUMN_VIEW(table->view), FALSE);
	table->scroller = gtk_scrolled_window_new();
	gtk_scrolled_window_set_child(GTK_SCROLLED_WINDOW(table->scroller), table->view);
	table->control = btrcGtkControlNew(id, table->scroller);
	if (table->control == NULL) {
		g_object_unref(table->selection);
		g_object_unref(table->rows);
		g_array_unref(table->columns);
		freeTableRows(&table->cache);
		g_free(table);
		return NULL;
	}
	btrcGtkControlOnDestroy(table->control, releaseTable, table);
	g_signal_connect(table->selection, "selection-changed", G_CALLBACK(onTableSelection), table->control);
	g_signal_connect(table->view, "activate", G_CALLBACK(onTableActivated), table->control);
	g_signal_connect(gtk_column_view_get_sorter(GTK_COLUMN_VIEW(table->view)), "changed", G_CALLBACK(onTableSorted), table->control);
	return table->control;
}

void btrcShimTableAddColumn(BtrcShimControl* control, int column, const char* title, double width, unsigned int flags) {
	Table* table = tableOf(control);
	if (table == NULL || columnIndex(table, column) >= 0) { return; }
	ColumnStyle style = columnStyle(flags, width);
	Column entry = {column, flags, NULL};
	g_array_append_val(table->columns, entry);
	GtkListItemFactory* factory = gtk_signal_list_item_factory_new();
	g_object_set_data(G_OBJECT(factory), "btrc-table", table);
	g_signal_connect(factory, "setup", G_CALLBACK(setupCell), GINT_TO_POINTER(column));
	g_signal_connect(factory, "bind", G_CALLBACK(bindCell), NULL);
	g_signal_connect(factory, "unbind", G_CALLBACK(unbindCell), NULL);
	GtkColumnViewColumn* view = gtk_column_view_column_new(textOf(title), factory);
	gtk_column_view_column_set_resizable(view, style.resizable);
	if (style.width >= 0) { gtk_column_view_column_set_fixed_width(view, style.width); }
	else { gtk_column_view_column_set_expand(view, TRUE); }
	if (style.sortable) {
		GtkSorter* sorter = GTK_SORTER(gtk_custom_sorter_new(keepOrder, NULL, NULL));
		gtk_column_view_column_set_sorter(view, sorter);
		g_object_unref(sorter);
	}
	g_array_index(table->columns, Column, table->columns->len - 1).view = view;
	gtk_column_view_append_column(GTK_COLUMN_VIEW(table->view), view);
	g_object_unref(view);
}

/* The rows' cells are forgotten, and those on screen asked for again. */
void btrcShimTableReloadRows(BtrcShimControl* control, int first, int count) {
	Table* table = tableOf(control);
	if (table == NULL || count <= 0) { return; }
	GHashTableIter iterator;
	gpointer key = NULL;
	g_hash_table_iter_init(&iterator, table->cache.bound);
	while (g_hash_table_iter_next(&iterator, &key, NULL)) {
		reloadBoundRow(table, GPOINTER_TO_INT(key), (RowSpan){first, count});
	}
}

/* Popovers: a GtkPopover holding the host, pointing at the anchor's frame
 * or a rectangle of the window. Its parent is the window's content, which
 * outlives any anchor. */

static void onPopoverClosed(GtkPopover* widget, gpointer data) {
	Popover* popover = popoverOf(data);
	(void)widget;
	if (popover == NULL || popover->closing) { return; }
	viewAction(popover->control, BTRC_SHIM_EVENT_POPOVER_CLOSED, 1);
}

static void releasePopover(void* state) {
	Popover* popover = state;
	g_signal_handlers_disconnect_by_data(popover->popover, popover->control);
	freePopover(popover);
}

static void watchPopover(Popover* popover) {
	btrcGtkControlOnDestroy(popover->control, releasePopover, popover);
}

static void listenPopover(Popover* popover) {
	g_signal_connect(popover->popover, "closed", G_CALLBACK(onPopoverClosed), popover->control);
}

static bool anchorBounds(BtrcShimControl* anchor, GtkWidget* content, PopupArea* area) {
	graphene_rect_t bounds;
	if (!gtk_widget_compute_bounds(btrcGtkControlWidget(anchor), content, &bounds)) { return false; }
	*area = (PopupArea){bounds.origin.x, bounds.origin.y, bounds.size.width, bounds.size.height};
	return true;
}

static void pointPopover(void* widget, int x, int y, int width, int height, int side) {
	GdkRectangle pointing = {x, y, width, height};
	static const GtkPositionType positions[] = {
		[POPUP_BOTTOM] = GTK_POS_BOTTOM, [POPUP_TOP] = GTK_POS_TOP, [POPUP_LEFT] = GTK_POS_LEFT, [POPUP_RIGHT] = GTK_POS_RIGHT
	};
	gtk_popover_set_pointing_to(GTK_POPOVER(widget), &pointing);
	gtk_popover_set_position(GTK_POPOVER(widget), positions[side]);
}

static void onDialogResponse(AdwAlertDialog* widget, const char* response, gpointer data) {
	Dialog* dialog = dialogOf(data);
	(void)widget;
	/* AdwAlertDialog reports both buttons and dismissals here. AdwDialog's
	 * closed signal can precede this response and carries no button id.
	 * Ignore the close response when the program ended the dialog. */
	if (dialog != NULL) { answerDialog(dialog->control, &dialog->shown, response); }
}

/* A dialog takes the keyboard once it is on screen, so that Escape and
 * Return reach it even when nothing in the window had the focus. */
static void onDialogMapped(GtkWidget* widget, gpointer data) {
	(void)data;
	GtkRoot* root = gtk_widget_get_root(widget);
	GtkWidget* focus = root == NULL ? NULL : gtk_root_get_focus(root);
	if (focus != NULL && gtk_widget_is_ancestor(focus, widget)) { return; }
	if (!gtk_widget_grab_focus(widget)) { gtk_widget_child_focus(widget, GTK_DIR_TAB_FORWARD); }
}

static void attachDialog(Dialog* dialog) {
	adw_alert_dialog_set_extra_child(ADW_ALERT_DIALOG(dialog->dialog), dialog->host->canvas);
	adw_alert_dialog_set_close_response(ADW_ALERT_DIALOG(dialog->dialog), "close");
	g_signal_connect(dialog->dialog, "response", G_CALLBACK(onDialogResponse), dialog->control);
	g_signal_connect(dialog->dialog, "map", G_CALLBACK(onDialogMapped), dialog->control);
}

static void releaseDialog(void* state) {
	Dialog* dialog = state;
	g_signal_handlers_disconnect_by_data(dialog->dialog, dialog->control);
	if (dialog->shown) { adw_dialog_force_close(ADW_DIALOG(dialog->dialog)); }
	adw_alert_dialog_set_extra_child(ADW_ALERT_DIALOG(dialog->dialog), NULL);
	hostFree(dialog->host);
	g_free(dialog);
}

static void watchDialog(Dialog* dialog) {
	btrcGtkControlOnDestroy(dialog->control, releaseDialog, dialog);
}

/* Tab views. Documents are libadwaita's tab view under its tab bar, which
 * reorders by drag and closes through BTRC: a close a person asks for on a
 * tab that is not closable is refused without a word, since libadwaita
 * draws a close button on every tab that is not pinned. Fixed pages are a
 * view stack under a view switcher. Each tab's content is a host. */

static void settleWindow(BtrcShimWindow* window) {
	if (windowAlive(window)) { btrcGtkCanvasSettle(window->content); }
}

static bool resolveHostFrame(Host* host, int width, int height, GtkWidget** reference, int* exposed) {
	Split* split = splitOf(host->view);
	if (split != NULL) {
		*reference = windowAlive(split->window) ? split->window->content : NULL;
		AdwOverlaySplitView* sidebar = sidebarOf(split, host->index);
		bool shown = sidebar == NULL || adw_overlay_split_view_get_show_sidebar(sidebar);
		*exposed = viewExposure(shown && gtk_widget_get_mapped(host->canvas), width, height);
		return true;
	}
	Tabs* tabs = tabsOf(host->view);
	if (tabs != NULL) {
		*reference = tabs->box;
		GtkWidget* current = selectedCanvas(tabs);
		*exposed = viewExposure(current == host->canvas && gtk_widget_get_mapped(host->canvas), width, height);
		return true;
	}
	return false;
}

static void reportSiblingHosts(Host* host) {
	Split* split = splitOf(host->view);
	if (split != NULL) { reportSplitHosts(split, host); }
	else { reportTabs(tabsOf(host->view), host); }
}

static void onTabSelected(GObject* object, GParamSpec* property, gpointer data) {
	Tabs* tabs = tabsOf(data);
	(void)object;
	(void)property;
	if (tabs == NULL) { return; }
	reportTabs(tabs, NULL);
	if (tabs->silent) { return; }
	Tab* tab = tabOfHost(tabs, selectedCanvas(tabs));
	if (tab != NULL) { viewAction(tabs->control, BTRC_SHIM_EVENT_TAB_SELECTED, tab->tab); }
}

/* A person's close asks BTRC, which removes the tab or keeps it. */
static gboolean onClosePage(AdwTabView* view, AdwTabPage* page, gpointer data) {
	Tabs* tabs = tabsOf(data);
	if (tabs == NULL || tabs->removing) {
		adw_tab_view_close_page_finish(view, page, TRUE);
		return GDK_EVENT_STOP;
	}
	Tab* tab = tabOfHost(tabs, adw_tab_page_get_child(page));
	adw_tab_view_close_page_finish(view, page, FALSE);
	if (tab != NULL && tab->closable) { viewAction(tabs->control, BTRC_SHIM_EVENT_TAB_CLOSE_REQUESTED, tab->tab); }
	return GDK_EVENT_STOP;
}

static void onPageReordered(AdwTabView* view, AdwTabPage* page, int position, gpointer data) {
	Tabs* tabs = tabsOf(data);
	(void)view;
	Tab* tab = moveTab(tabs, adw_tab_page_get_child(page), position);
	if (tab == NULL) { return; }
	tabMoved(tabs->control, tab->tab, position);
}

static void onAddTab(GtkButton* button, gpointer data) {
	(void)button;
	viewAction(data, BTRC_SHIM_EVENT_TAB_ADD_REQUESTED, 0);
}

static void releaseTabs(void* state) {
	Tabs* tabs = state;
	g_signal_handlers_disconnect_by_data(tabs->view, tabs->control);
	freeTabs(tabs);
}

BtrcShimControl* btrcShimTabsCreate(unsigned int id, int style) {
	Tabs* tabs = g_new0(Tabs, 1);
	tabs->kind = KIND_TABS;
	tabs->documents = style != BTRC_SHIM_TABS_PAGES;
	tabs->box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
	if (tabs->documents) {
		tabs->view = GTK_WIDGET(adw_tab_view_new());
		tabs->bar = GTK_WIDGET(adw_tab_bar_new());
		adw_tab_bar_set_view(ADW_TAB_BAR(tabs->bar), ADW_TAB_VIEW(tabs->view));
		adw_tab_bar_set_autohide(ADW_TAB_BAR(tabs->bar), FALSE);
	} else {
		tabs->view = adw_view_stack_new();
		tabs->bar = adw_view_switcher_new();
		adw_view_switcher_set_stack(ADW_VIEW_SWITCHER(tabs->bar), ADW_VIEW_STACK(tabs->view));
		adw_view_switcher_set_policy(ADW_VIEW_SWITCHER(tabs->bar), ADW_VIEW_SWITCHER_POLICY_WIDE);
		gtk_widget_set_halign(tabs->bar, GTK_ALIGN_CENTER);
	}
	gtk_widget_set_vexpand(tabs->view, TRUE);
	gtk_box_append(GTK_BOX(tabs->box), tabs->bar);
	gtk_box_append(GTK_BOX(tabs->box), tabs->view);
	tabs->control = btrcGtkControlNew(id, tabs->box);
	if (tabs->control == NULL) {
		freeTabs(tabs);
		return NULL;
	}
	btrcGtkControlOnDestroy(tabs->control, releaseTabs, tabs);
	if (tabs->documents) {
		g_signal_connect(tabs->view, "notify::selected-page", G_CALLBACK(onTabSelected), tabs->control);
		g_signal_connect(tabs->view, "close-page", G_CALLBACK(onClosePage), tabs->control);
		g_signal_connect(tabs->view, "page-reordered", G_CALLBACK(onPageReordered), tabs->control);
	} else {
		g_signal_connect(tabs->view, "notify::visible-child", G_CALLBACK(onTabSelected), tabs->control);
	}
	return tabs->control;
}

void btrcShimTabsSetAddButton(BtrcShimControl* control, bool shown) {
	Tabs* tabs = tabsOf(control);
	if (tabs == NULL || !tabs->documents) { return; }
	if (shown && tabs->add == NULL) {
		tabs->add = gtk_button_new_from_icon_name("tab-new-symbolic");
		gtk_widget_add_css_class(tabs->add, "flat");
		gtk_widget_set_tooltip_text(tabs->add, "New Tab");
		g_signal_connect(tabs->add, "clicked", G_CALLBACK(onAddTab), control);
		adw_tab_bar_set_end_action_widget(ADW_TAB_BAR(tabs->bar), tabs->add);
	} else if (!shown && tabs->add != NULL) {
		adw_tab_bar_set_end_action_widget(ADW_TAB_BAR(tabs->bar), NULL);
		tabs->add = NULL;
	}
}

/* Backdrops: GTK has no system material to ask for, and a Wayland
 * compositor offers a client none, so only the plain window is possible. */

bool btrcShimWindowSetBackdrop(BtrcShimWindow* window, int kind) {
	(void)window;
	return kind == BTRC_SHIM_BACKDROP_NONE;
}

const char* btrcShimBackdropLimitation(void) { return "GTK has no system backdrop material: a Wayland compositor offers clients none to request"; }

#define BTRC_GTK_ENTRY(type, function, member, parameters, arguments) .member = function,
#define BTRC_GTK_VOID_ENTRY(function, member, parameters, arguments) .member = function,
const BtrcShimHostFamily btrcGtkHostFamily = {.size = sizeof(BtrcShimHostFamily), BTRC_SHIM_HOST(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
const BtrcShimToolbarFamily btrcGtkToolbarFamily = {.size = sizeof(BtrcShimToolbarFamily), BTRC_SHIM_TOOLBAR(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
const BtrcShimToolbarSearchFamily btrcGtkToolbarSearchFamily = {.size = sizeof(BtrcShimToolbarSearchFamily), BTRC_SHIM_TOOLBAR_SEARCH(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
const BtrcShimToolbarFocusFamily btrcGtkToolbarFocusFamily = {.size = sizeof(BtrcShimToolbarFocusFamily), BTRC_SHIM_TOOLBAR_FOCUS(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
const BtrcShimSplitFamily btrcGtkSplitFamily = {.size = sizeof(BtrcShimSplitFamily), BTRC_SHIM_SPLIT(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
const BtrcShimTableFamily btrcGtkTableFamily = {.size = sizeof(BtrcShimTableFamily), BTRC_SHIM_TABLE(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
const BtrcShimPopoverFamily btrcGtkPopoverFamily = {.size = sizeof(BtrcShimPopoverFamily), BTRC_SHIM_POPOVER(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
const BtrcShimDialogFamily btrcGtkDialogFamily = {.size = sizeof(BtrcShimDialogFamily), BTRC_SHIM_DIALOG(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
const BtrcShimTabsFamily btrcGtkTabsFamily = {.size = sizeof(BtrcShimTabsFamily), BTRC_SHIM_TABS(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
const BtrcShimBackdropFamily btrcGtkBackdropFamily = {.size = sizeof(BtrcShimBackdropFamily), BTRC_SHIM_BACKDROP(BTRC_GTK_ENTRY, BTRC_GTK_VOID_ENTRY)};
