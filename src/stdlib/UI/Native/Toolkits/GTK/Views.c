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
static struct Host* hostNew(BtrcShimControl* view, int index);
static void reportHostFrame(struct Host* host);
static void setAccessibleLabel(GtkWidget* widget, const char* label) {
	gtk_accessible_update_property(GTK_ACCESSIBLE(widget), GTK_ACCESSIBLE_PROPERTY_LABEL, label, -1);
}
struct Table;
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

static void onSplitHostResized(Host* host);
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

static Host* hostOf(BtrcShimControl* control) { return recordOf(control, KIND_HOST); }

static BtrcShimWindow* hostWindow(Host* host) { return btrcGtkControlWindow(host->view); }

static void redrawWindow(BtrcShimWindow* window) {
	if (windowAlive(window)) { gtk_widget_queue_draw(window->content); }
}

void btrcShimHostBeginPlacement(BtrcShimControl* control) {
	Host* host = hostOf(control);
	if (host != NULL) { btrcGtkCanvasBegin(host->canvas); }
}

void btrcShimHostPlace(BtrcShimControl* control, BtrcShimControl* placed, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	Host* host = hostOf(control);
	if (host == NULL || btrcGtkControlClosed(placed) || btrcGtkControlSlot(placed) == NULL) { return; }
	btrcGtkControlSetWindow(placed, hostWindow(host));
	btrcGtkCanvasPlace(host->canvas, btrcGtkControlSlot(placed), x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcShimHostPlaceHole(BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	Host* host = hostOf(control);
	if (host != NULL) { btrcGtkCanvasPlaceHole(host->canvas, x, y, width, height, clipX, clipY, clipWidth, clipHeight); }
}

static void onDialogPlaced(Host* host);

/* A control the placement left out no longer belongs to the host's window.
 * A dialog's content asks for the room its controls take. */
void btrcShimHostEndPlacement(BtrcShimControl* control) {
	Host* host = hostOf(control);
	if (host == NULL) { return; }
	viewEndPlacement(host);
	onDialogPlaced(host);
	redrawWindow(hostWindow(host));
}

double btrcShimHostWidth(BtrcShimControl* control) {
	Host* host = hostOf(control);
	return host == NULL ? 0.0 : (double)gtk_widget_get_width(host->canvas);
}

double btrcShimHostHeight(BtrcShimControl* control) {
	Host* host = hostOf(control);
	return host == NULL ? 0.0 : (double)gtk_widget_get_height(host->canvas);
}

/* The toolbar: GNOME puts a window's commands in its header bar, so the
 * items go there, at its start, and after a flexible space at its end. The
 * header bar is outside the content, which keeps all of its height. */

typedef struct Toolbar {
	int kind;
	BtrcShimControl* control;
	BtrcShimWindow* window;
	GtkWidget* start;
	GtkWidget* end;
	bool trailing;
	bool silent;
	GArray* items;
} Toolbar;

static Toolbar* toolbarOf(BtrcShimControl* control) { return recordOf(control, KIND_TOOLBAR); }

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

static void addItem(Toolbar* toolbar, int item, GtkWidget* widget, int kind, bool symbol) {
	gtk_box_append(GTK_BOX(toolbar->trailing ? toolbar->end : toolbar->start), widget);
	ToolItem entry = {item, widget, kind, symbol};
	g_array_append_val(toolbar->items, entry);
}

static ToolItem* findItem(Toolbar* toolbar, int item) {
	return toolbar == NULL ? NULL : viewTool((ToolSpan){(ToolItem*)toolbar->items->data, (int)toolbar->items->len}, item);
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

void btrcShimToolbarAddButton(BtrcShimControl* control, int item, const char* label, const char* symbol, const char* toolTip) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	GtkWidget* button = gtk_button_new();
	g_object_set_data(G_OBJECT(button), "btrc-item", GINT_TO_POINTER(item));
	bool icon = labelButton(button, VIEW_BUTTON, label, symbol, toolTip);
	g_signal_connect(button, "clicked", G_CALLBACK(onToolClicked), control);
	addItem(toolbar, item, button, VIEW_BUTTON, icon);
}

void btrcShimToolbarAddToggle(BtrcShimControl* control, int item, const char* label, const char* symbol, bool checked) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	GtkWidget* button = gtk_toggle_button_new();
	g_object_set_data(G_OBJECT(button), "btrc-item", GINT_TO_POINTER(item));
	bool icon = labelButton(button, VIEW_TOGGLE, label, symbol, NULL);
	gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), checked);
	g_signal_connect(button, "toggled", G_CALLBACK(onToolToggled), control);
	addItem(toolbar, item, button, VIEW_TOGGLE, icon);
}

void btrcShimToolbarAddMenu(BtrcShimControl* control, int item, const char* label, const char* symbol, BtrcShimMenu* menu) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	GtkWidget* button = btrcGtkMenuButton(menu, control);
	bool icon = labelButton(button, VIEW_MENU, label, symbol, NULL);
	addItem(toolbar, item, button, VIEW_MENU, icon);
}

void btrcShimToolbarAddSearch(BtrcShimControl* control, int item, const char* placeholder) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	GtkWidget* entry = gtk_search_entry_new();
	g_object_set_data(G_OBJECT(entry), "btrc-item", GINT_TO_POINTER(item));
	gtk_search_entry_set_placeholder_text(GTK_SEARCH_ENTRY(entry), placeholder == NULL || placeholder[0] == '\0' ? NULL : placeholder);
	setAccessibleLabel(entry, textOf(placeholder));
	g_signal_connect(entry, "changed", G_CALLBACK(onToolSearch), control);
	addItem(toolbar, item, entry, VIEW_SEARCH, false);
}

/* A flexible space sends what follows to the bar's end; a fixed one is a gap. */
void btrcShimToolbarAddSpace(BtrcShimControl* control, bool flexible) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	if (flexible) {
		toolbar->trailing = true;
		return;
	}
	GtkWidget* gap = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
	gtk_widget_set_size_request(gap, 12, -1);
	gtk_box_append(GTK_BOX(toolbar->trailing ? toolbar->end : toolbar->start), gap);
}

void btrcShimToolbarAddSeparator(BtrcShimControl* control) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar != NULL) { gtk_box_append(GTK_BOX(toolbar->trailing ? toolbar->end : toolbar->start), gtk_separator_new(GTK_ORIENTATION_VERTICAL)); }
}

void btrcShimToolbarSetItemEnabled(BtrcShimControl* control, int item, bool enabled) {
	ToolItem* entry = findItem(toolbarOf(control), item);
	if (entry != NULL) { gtk_widget_set_sensitive(entry->widget, enabled); }
}

void btrcShimToolbarSetItemChecked(BtrcShimControl* control, int item, bool checked) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar != NULL) { setToolCheck(findItem(toolbar, item), &toolbar->silent, checked); }
}

void btrcShimToolbarFocusSearch(BtrcShimControl* control, int item) {
	focusToolSearch(findItem(toolbarOf(control), item));
}

void btrcShimToolbarSetSearchText(BtrcShimControl* control, int item, const char* text) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar != NULL) { setToolSearch(findItem(toolbar, item), &toolbar->silent, text); }
}

void btrcShimToolbarSetItemLabel(BtrcShimControl* control, int item, const char* label) {
	labelTool(findItem(toolbarOf(control), item), label);
}

double btrcShimToolbarContentInset(BtrcShimControl* control) {
	(void)control;
	return 0.0;
}

/* Split views: libadwaita's overlay split view, the sidebar at the start
 * and, with three panes, a second one inside it whose sidebar is the
 * inspector at the end. Each sidebar takes a share of the width between
 * its minimum and maximum, and hides when collapsed. libadwaita's split
 * views have no divider to drag, so a pane's width changes with the
 * window's. The split fills the window's content below its controls. */

typedef struct Split {
	int kind;
	BtrcShimControl* control;
	BtrcShimWindow* window;
	int panes;
	GtkWidget* outer;
	GtkWidget* inner;
	Host* hosts[3];
	GPtrArray* canvases;
	/* The sidebar's navigation list, once it has items. */
	GtkWidget* list;
	GtkWidget* scroller;
	GArray* items;
	bool silent;
} Split;

static Split* splitOf(BtrcShimControl* control) { return recordOf(control, KIND_SPLIT); }

static void onSplitHostResized(Host* host) {
	Split* split = splitOf(host->view);
	if (split != NULL) { splitResized(split->control, host->index, host->frame.width); }
}

/* The split view whose sidebar is `pane`: the sidebar, or the inspector. */
static AdwOverlaySplitView* sidebarOf(Split* split, int pane) {
	if (pane == 0) { return ADW_OVERLAY_SPLIT_VIEW(split->outer); }
	if (pane == 2 && split->inner != NULL) { return ADW_OVERLAY_SPLIT_VIEW(split->inner); }
	return NULL;
}

static void onSidebarShown(GObject* object, GParamSpec* property, gpointer data) {
	Split* split = splitOf(data);
	(void)property;
	if (split == NULL) { return; }
	reportSplitHosts(split->hosts, split->panes, NULL);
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

BtrcShimControl* btrcShimSplitPane(BtrcShimControl* control, int pane) {
	Split* split = splitOf(control);
	return split == NULL || pane < 0 || pane >= split->panes ? NULL : split->hosts[pane]->control;
}

/* A sidebar's share follows the preferred width in the split's width now. */
void btrcShimSplitSetWidths(BtrcShimControl* control, int pane, double minimum, double preferred, double maximum) {
	Split* split = splitOf(control);
	AdwOverlaySplitView* view = split == NULL ? NULL : sidebarOf(split, pane);
	if (view == NULL) { return; }
	SidebarWidths sizes = viewSidebarWidths(gtk_widget_get_width(GTK_WIDGET(view)), minimum, preferred, maximum);
	adw_overlay_split_view_set_sidebar_width_unit(view, ADW_LENGTH_UNIT_PX);
	adw_overlay_split_view_set_min_sidebar_width(view, sizes.minimum);
	adw_overlay_split_view_set_max_sidebar_width(view, sizes.maximum);
	if (sizes.fraction > 0.0) { adw_overlay_split_view_set_sidebar_width_fraction(view, sizes.fraction); }
}

void btrcShimSplitSetCollapsed(BtrcShimControl* control, int pane, bool collapsed) {
	Split* split = splitOf(control);
	AdwOverlaySplitView* view = split == NULL ? NULL : sidebarOf(split, pane);
	if (view == NULL) { return; }
	split->silent = true;
	adw_overlay_split_view_set_show_sidebar(view, !collapsed);
	split->silent = false;
	reportSplitHosts(split->hosts, split->panes, NULL);
}

bool btrcShimSplitCollapsed(BtrcShimControl* control, int pane) {
	Split* split = splitOf(control);
	AdwOverlaySplitView* view = split == NULL ? NULL : sidebarOf(split, pane);
	return view != NULL && !adw_overlay_split_view_get_show_sidebar(view);
}

double btrcShimSplitWidth(BtrcShimControl* control, int pane) {
	Split* split = splitOf(control);
	if (split == NULL || pane < 0 || pane >= split->panes) { return 0.0; }
	if (pane == 0 && split->scroller != NULL) { return (double)gtk_widget_get_width(split->scroller); }
	return (double)gtk_widget_get_width(split->hosts[pane]->canvas);
}

static void onSplitRow(GtkListBox* list, GtkListBoxRow* row, gpointer data) {
	Split* split = splitOf(data);
	(void)list;
	if (split == NULL || split->silent || row == NULL) { return; }
	viewAction(split->control, BTRC_SHIM_EVENT_SPLIT_ITEM, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(row), "btrc-item")));
}

/* The sidebar becomes GNOME's navigation sidebar: a list whose rows are
 * indented under their parents. */
void btrcShimSplitAddItem(BtrcShimControl* control, int item, int parent, const char* label, const char* symbol) {
	Split* split = splitOf(control);
	if (split == NULL) { return; }
	if (split->list == NULL) {
		split->items = g_array_new(FALSE, TRUE, sizeof(SplitItem));
		split->list = gtk_list_box_new();
		gtk_widget_add_css_class(split->list, "navigation-sidebar");
		gtk_list_box_set_selection_mode(GTK_LIST_BOX(split->list), GTK_SELECTION_SINGLE);
		g_signal_connect(split->list, "row-selected", G_CALLBACK(onSplitRow), control);
		split->scroller = gtk_scrolled_window_new();
		gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(split->scroller), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
		gtk_scrolled_window_set_child(GTK_SCROLLED_WINDOW(split->scroller), split->list);
		adw_overlay_split_view_set_sidebar(ADW_OVERLAY_SPLIT_VIEW(split->outer), split->scroller);
	}
	SplitItem entry = {.item = item};
	viewSplitInsert((SplitItem*)split->items->data, (int)split->items->len, parent, &entry);
	GtkWidget* box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
	gtk_widget_set_margin_start(box, 12 * entry.depth);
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
	entry.row = row;
	split->silent = true;
	gtk_list_box_insert(GTK_LIST_BOX(split->list), row, entry.position);
	split->silent = false;
	g_array_append_val(split->items, entry);
}

void btrcShimSplitSelectItem(BtrcShimControl* control, int item) {
	Split* split = splitOf(control);
	if (split == NULL || split->list == NULL) { return; }
	SplitItem* entry = viewSplitItem((SplitItem*)split->items->data, (int)split->items->len, item);
	split->silent = true;
	if (entry == NULL) { gtk_list_box_unselect_all(GTK_LIST_BOX(split->list)); }
	else { gtk_list_box_select_row(GTK_LIST_BOX(split->list), GTK_LIST_BOX_ROW(entry->row)); }
	split->silent = false;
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

static Table* tableOf(BtrcShimControl* control) { return recordOf(control, KIND_TABLE); }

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

void btrcShimTableSetRowCount(BtrcShimControl* control, int rows) {
	changeModelRows(viewModel(tableOf(control)), rows);
}

void btrcShimTableSetCell(BtrcShimControl* control, int row, int column, const char* text, const char* symbol, bool checked) {
	Table* table = tableOf(control);
	int at = modelCell(viewModel(table), row, column);
	if (at < 0) { return; }
	setBoundCell(&table->cache, row, (int)table->columns->len, at, text, symbol, checked);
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

void btrcShimTableSetOutline(BtrcShimControl* control, int row, int depth, bool expandable, bool expanded) {
	Table* table = tableOf(control);
	if (table == NULL || !tableRow((int)table->rows->count, row)) { return; }
	setBoundOutline(&table->cache, row, depth, expandable, expanded);
}

void btrcShimTableSetSelection(BtrcShimControl* control, int first, int count, bool extend) {
	selectModelRows(viewModel(tableOf(control)), first, count, extend);
}

int btrcShimTableSelectedCount(BtrcShimControl* control) {
	Table* table = tableOf(control);
	return table == NULL ? 0 : selectedRowCount(table->selection);
}

int btrcShimTableSelected(BtrcShimControl* control, int index) {
	Table* table = tableOf(control);
	return table == NULL ? -1 : selectedRow(table->selection, index);
}

void btrcShimTableScrollToRow(BtrcShimControl* control, int row) {
	Table* table = tableOf(control);
	if (table != NULL && tableRow((int)table->rows->count, row)) { gtk_column_view_scroll_to(GTK_COLUMN_VIEW(table->view), (guint)row, NULL, GTK_LIST_SCROLL_NONE, NULL); }
}

void btrcShimTableSetSort(BtrcShimControl* control, int column, bool ascending) {
	sortModelRows(viewModel(tableOf(control)), column, ascending);
}

/* Popovers: a GtkPopover holding the host, pointing at the anchor's frame
 * or a rectangle of the window. Its parent is the window's content, which
 * outlives any anchor. */

static Popover* popoverOf(BtrcShimControl* control) { return recordOf(control, KIND_POPOVER); }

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

BtrcShimControl* btrcShimPopoverCreate(unsigned int id) {
	Popover* popover = g_new0(Popover, 1);
	popover->kind = KIND_POPOVER;
	popover->popover = gtk_popover_new();
	popover->control = btrcGtkControlNewPart(id, popover->popover);
	if (popover->control == NULL) {
		g_free(popover);
		return NULL;
	}
	btrcGtkControlOnDestroy(popover->control, releasePopover, popover);
	popover->host = hostNew(popover->control, 0);
	if (popover->host == NULL) {
		btrcShimControlDestroy(popover->control);
		return NULL;
	}
	gtk_popover_set_child(GTK_POPOVER(popover->popover), popover->host->canvas);
	g_signal_connect(popover->popover, "closed", G_CALLBACK(onPopoverClosed), popover->control);
	return popover->control;
}

void btrcShimPopoverSetSize(BtrcShimControl* control, double width, double height) {
	Popover* popover = popoverOf(control);
	if (popover != NULL) { btrcGtkCanvasSetNatural(popover->host->canvas, (int)(width + 0.5), (int)(height + 0.5)); }
}

bool btrcShimPopoverShow(BtrcShimControl* control, BtrcShimControl* anchor, BtrcShimWindow* window, double x, double y, double width, double height, int edge) {
	Popover* popover = popoverOf(control);
	if (popover == NULL) { return false; }
	BtrcShimWindow* owner = anchor != NULL && !btrcGtkControlClosed(anchor) ? btrcGtkControlWindow(anchor) : window;
	if (!windowAlive(owner)) { return false; }
	graphene_rect_t area = GRAPHENE_RECT_INIT((float)x, (float)y, (float)fmax(1.0, width), (float)fmax(1.0, height));
	if (anchor != NULL && !gtk_widget_compute_bounds(btrcGtkControlWidget(anchor), owner->content, &area)) { return false; }
	movePopover(popover, owner, owner->content);
	GdkRectangle pointing = {(int)floor(area.origin.x), (int)floor(area.origin.y), MAX(1, (int)ceil(area.size.width)), MAX(1, (int)ceil(area.size.height))};
	gtk_popover_set_pointing_to(GTK_POPOVER(popover->popover), &pointing);
	bool rightToLeft = gtk_widget_get_direction(owner->content) == GTK_TEXT_DIR_RTL;
	static const GtkPositionType positions[] = {
		[POPUP_BOTTOM] = GTK_POS_BOTTOM, [POPUP_TOP] = GTK_POS_TOP, [POPUP_LEFT] = GTK_POS_LEFT, [POPUP_RIGHT] = GTK_POS_RIGHT
	};
	gtk_popover_set_position(GTK_POPOVER(popover->popover), positions[popupSide(edge, rightToLeft)]);
	gtk_popover_popup(GTK_POPOVER(popover->popover));
	return true;
}

void btrcShimPopoverClose(BtrcShimControl* control) {
	closePopover(popoverOf(control));
}

/* Content dialogs: libadwaita's alert dialog with the host as its extra
 * child, which asks for the room its controls take. The dialog is shown
 * inside its window, which takes no input meanwhile. */

typedef struct Dialog {
	int kind;
	BtrcShimControl* control;
	BtrcShimWindow* window;
	GtkWidget* dialog;
	Host* host;
	bool shown;
	bool forced;
} Dialog;

static Dialog* dialogOf(BtrcShimControl* control) { return recordOf(control, KIND_DIALOG); }

static void onDialogPlaced(Host* host) {
	if (dialogOf(host->view) == NULL) { return; }
	int width = 0;
	int height = 0;
	btrcGtkCanvasExtent(host->canvas, &width, &height);
	btrcGtkCanvasSetNatural(host->canvas, width, height);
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

BtrcShimControl* btrcShimDialogCreate(BtrcShimWindow* window, unsigned int id, const char* title) {
	if (!windowAlive(window)) { return NULL; }
	Dialog* dialog = g_new0(Dialog, 1);
	dialog->kind = KIND_DIALOG;
	dialog->window = window;
	dialog->dialog = GTK_WIDGET(adw_alert_dialog_new(textOf(title), NULL));
	dialog->control = btrcGtkControlNewPart(id, dialog->dialog);
	if (dialog->control == NULL) {
		g_free(dialog);
		return NULL;
	}
	btrcGtkControlSetWindow(dialog->control, window);
	btrcGtkControlOnDestroy(dialog->control, releaseDialog, dialog);
	dialog->host = hostNew(dialog->control, 0);
	if (dialog->host == NULL) {
		btrcShimControlDestroy(dialog->control);
		return NULL;
	}
	attachDialog(dialog);
	return dialog->control;
}

/* Forcing a close during libadwaita's opening animation can leave that
 * alert unable to take keys. On the next show, keep the host and its
 * controls and give them a fresh alert. Disconnect the old one first so
 * a late close cannot dismiss the new presentation. */
static void renewDialog(Dialog* dialog) {
	AdwAlertDialog* old = ADW_ALERT_DIALOG(dialog->dialog);
	AdwAlertDialog* next = ADW_ALERT_DIALOG(adw_alert_dialog_new(adw_alert_dialog_get_heading(old), NULL));
	copyDialogResponses(old, next);
	g_signal_handlers_disconnect_by_data(old, dialog->control);
	adw_alert_dialog_set_extra_child(old, NULL);
	dialog->dialog = GTK_WIDGET(next);
	btrcGtkControlReplaceWidget(dialog->control, dialog->dialog);
	attachDialog(dialog);
	dialog->forced = false;
}

/* The responses in GNOME's order: close, secondary, then the primary one,
 * which is the suggested action. */
void btrcShimDialogSetButtons(BtrcShimControl* control, const char* primary, const char* secondary, const char* close, int defaultButton) {
	Dialog* dialog = dialogOf(control);
	if (dialog == NULL) { return; }
	const char* chosen = defaultButton == BTRC_SHIM_DIALOG_PRIMARY ? "primary" :
		defaultButton == BTRC_SHIM_DIALOG_SECONDARY ? "secondary" : defaultButton == BTRC_SHIM_DIALOG_CLOSE ? "close" : NULL;
	setDialogResponses(dialog->dialog, primary, secondary, close, chosen, ADW_RESPONSE_SUGGESTED);
}

BtrcShimControl* btrcShimDialogContent(BtrcShimControl* control) {
	Dialog* dialog = dialogOf(control);
	return dialog == NULL ? NULL : dialog->host->control;
}

bool btrcShimDialogShow(BtrcShimControl* control) {
	Dialog* dialog = dialogOf(control);
	if (dialog == NULL || !windowAlive(dialog->window)) { return false; }
	if (dialog->shown) { return true; }
	if (dialog->forced) { renewDialog(dialog); }
	dialog->shown = true;
	adw_dialog_present(ADW_DIALOG(dialog->dialog), dialog->window->window);
	return true;
}

void btrcShimDialogClose(BtrcShimControl* control) {
	Dialog* dialog = dialogOf(control);
	if (dialog == NULL || !dialog->shown) { return; }
	dialog->shown = false;
	dialog->forced = true;
	adw_dialog_force_close(ADW_DIALOG(dialog->dialog));
}

/* Tab views. Documents are libadwaita's tab view under its tab bar, which
 * reorders by drag and closes through BTRC: a close a person asks for on a
 * tab that is not closable is refused without a word, since libadwaita
 * draws a close button on every tab that is not pinned. Fixed pages are a
 * view stack under a view switcher. Each tab's content is a host. */

static Tabs* tabsOf(BtrcShimControl* control) { return recordOf(control, KIND_TABS); }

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
	if (split != NULL) { reportSplitHosts(split->hosts, split->panes, host); }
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

BtrcShimControl* btrcShimTabsInsert(BtrcShimControl* control, int index, int number, const char* label, const char* symbol, bool closable) {
	Tabs* tabs = tabsOf(control);
	return insertTab(tabs, index, number, label, symbol, closable);
}

void btrcShimTabsRemove(BtrcShimControl* control, int number) {
	if (removeTab(tabsOf(control), number)) { redrawWindow(btrcGtkControlWindow(control)); }
}

void btrcShimTabsSelect(BtrcShimControl* control, int number) {
	Tabs* tabs = tabsOf(control);
	if (!selectTab(tabs, number)) { return; }
	BtrcShimWindow* window = btrcGtkControlWindow(control);
	if (windowAlive(window)) { btrcGtkCanvasSettle(window->content); }
	reportTabs(tabs, NULL);
	redrawWindow(window);
}

void btrcShimTabsSetLabel(BtrcShimControl* control, int number, const char* label) {
	labelTab(tabsOf(control), number, label);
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
