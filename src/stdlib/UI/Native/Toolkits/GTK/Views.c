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

enum { KIND_HOST = 0x484f5354, KIND_TOOLBAR, KIND_SPLIT, KIND_TABLE, KIND_POPOVER, KIND_DIALOG, KIND_TABS };

static void* recordOf(BtrcShimControl* control, int kind) {
	int* record = control == NULL ? NULL : btrcGtkControlState(control);
	return record != NULL && *record == kind ? record : NULL;
}

static void pushViewFrame(BtrcShimControl* view, unsigned int type, int data1, int data2, double x, double y, double originX, double originY) {
	BtrcShimEvent event = {0};
	event.type = type;
	event.data1 = data1;
	event.data2 = data2;
	event.x = (float)x;
	event.y = (float)y;
	event.wheelX = (float)originX;
	event.wheelY = (float)originY;
	btrcGtkControlPushEvent(view, &event, NULL);
}

static void pushView(BtrcShimControl* view, unsigned int type, int data1, int data2, double x, double y, int down, const char* text) {
	BtrcShimEvent event = {0};
	event.type = type;
	event.data1 = data1;
	event.data2 = data2;
	event.x = (float)x;
	event.y = (float)y;
	event.down = down;
	btrcGtkControlPushEvent(view, &event, text);
}

/* The theme's icon for a symbol: the first of its freedesktop names the
 * theme has, the symbolic one first, as a newly allocated name. */
static char* iconName(const char* symbol) {
	const char* names = btrcToolkitSymbolNames(symbol);
	if (names == NULL) { return NULL; }
	GtkIconTheme* theme = gtk_icon_theme_get_for_display(gdk_display_get_default());
	char** each = g_strsplit(names, " ", -1);
	char* found = NULL;
	for (char** name = each; *name != NULL && found == NULL; name++) {
		char* symbolic = g_strconcat(*name, "-symbolic", NULL);
		if (gtk_icon_theme_has_icon(theme, symbolic)) { found = symbolic; }
		else {
			g_free(symbolic);
			if (gtk_icon_theme_has_icon(theme, *name)) { found = g_strdup(*name); }
		}
	}
	g_strfreev(each);
	return found;
}

static const char* textOf(const char* text) { return text == NULL ? "" : text; }

static bool windowAlive(BtrcShimWindow* window) { return window != NULL && btrcGtkWindowWithId(window->id) == window; }

/* Hosts. */

typedef struct Host {
	int kind;
	BtrcShimControl* control;
	GtkWidget* canvas;
	BtrcShimControl* view;
	int index;
	int width;
	int height;
	double frameX;
	double frameY;
	int exposed;
	bool reported;
} Host;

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
	if (host->reported && host->width == width && host->height == height && host->frameX == originX && host->frameY == originY && host->exposed == exposed) { return; }
	bool widthChanged = host->width != width;
	host->width = width;
	host->height = height;
	host->frameX = originX;
	host->frameY = originY;
	host->exposed = exposed;
	host->reported = true;
	pushViewFrame(host->view, BTRC_SHIM_EVENT_HOST_RESIZED, host->index, exposed, (double)width, (double)height, originX, originY);
	if (widthChanged) { onSplitHostResized(host); }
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

static void hostFree(Host* host) {
	if (host != NULL) { btrcShimControlDestroy(host->control); }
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
	for (GtkWidget* slot = gtk_widget_get_first_child(host->canvas); slot != NULL; slot = gtk_widget_get_next_sibling(slot)) {
		BtrcShimControl* child = g_object_get_data(G_OBJECT(slot), "btrc-control");
		if (child != NULL && !btrcGtkSlotPlaced(slot)) { btrcGtkControlSetWindow(child, NULL); }
	}
	btrcGtkCanvasEnd(host->canvas);
	reportHostFrame(host);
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

typedef struct ToolItem {
	int item;
	GtkWidget* widget;
	bool symbol;
} ToolItem;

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

static void addItem(Toolbar* toolbar, int item, GtkWidget* widget, bool symbol) {
	gtk_box_append(GTK_BOX(toolbar->trailing ? toolbar->end : toolbar->start), widget);
	ToolItem entry = {item, widget, symbol};
	g_array_append_val(toolbar->items, entry);
}

static ToolItem* findItem(Toolbar* toolbar, int item) {
	for (guint index = 0; toolbar != NULL && index < toolbar->items->len; index++) {
		ToolItem* entry = &g_array_index(toolbar->items, ToolItem, index);
		if (entry->item == item) { return entry; }
	}
	return NULL;
}

/* A symbol shows as the icon, with the label as its tooltip; without one
 * the label is the button's text. */
static bool labelButton(GtkWidget* button, const char* label, const char* symbol, const char* toolTip) {
	char* icon = iconName(symbol);
	if (icon != NULL) {
		if (GTK_IS_MENU_BUTTON(button)) { gtk_menu_button_set_icon_name(GTK_MENU_BUTTON(button), icon); }
		else { gtk_button_set_icon_name(GTK_BUTTON(button), icon); }
		gtk_accessible_update_property(GTK_ACCESSIBLE(button), GTK_ACCESSIBLE_PROPERTY_LABEL, textOf(label), -1);
	} else if (GTK_IS_MENU_BUTTON(button)) {
		gtk_menu_button_set_label(GTK_MENU_BUTTON(button), textOf(label));
	} else {
		gtk_button_set_label(GTK_BUTTON(button), textOf(label));
	}
	const char* tip = toolTip != NULL && toolTip[0] != '\0' ? toolTip : icon != NULL ? label : NULL;
	gtk_widget_set_tooltip_text(button, tip != NULL && tip[0] != '\0' ? tip : NULL);
	g_free(icon);
	return icon != NULL;
}

static void onToolClicked(GtkButton* button, gpointer data) {
	BtrcShimControl* control = data;
	pushView(control, BTRC_SHIM_EVENT_TOOLBAR_ITEM, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(button), "btrc-item")), 0, 0.0, 0.0, 0, NULL);
}

static void onToolToggled(GtkToggleButton* button, gpointer data) {
	Toolbar* toolbar = toolbarOf(data);
	if (toolbar == NULL || toolbar->silent) { return; }
	bool on = gtk_toggle_button_get_active(button);
	pushView(data, BTRC_SHIM_EVENT_TOOLBAR_TOGGLE, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(button), "btrc-item")), on ? 1 : 0, 0.0, 0.0, on ? 1 : 0, NULL);
}

static void onToolSearch(GtkEditable* entry, gpointer data) {
	Toolbar* toolbar = toolbarOf(data);
	if (toolbar == NULL || toolbar->silent) { return; }
	pushView(data, BTRC_SHIM_EVENT_TOOLBAR_SEARCH, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(entry), "btrc-item")), 0, 0.0, 0.0, 0, gtk_editable_get_text(GTK_EDITABLE(entry)));
}

void btrcShimToolbarAddButton(BtrcShimControl* control, int item, const char* label, const char* symbol, const char* toolTip) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	GtkWidget* button = gtk_button_new();
	g_object_set_data(G_OBJECT(button), "btrc-item", GINT_TO_POINTER(item));
	bool icon = labelButton(button, label, symbol, toolTip);
	g_signal_connect(button, "clicked", G_CALLBACK(onToolClicked), control);
	addItem(toolbar, item, button, icon);
}

void btrcShimToolbarAddToggle(BtrcShimControl* control, int item, const char* label, const char* symbol, bool checked) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	GtkWidget* button = gtk_toggle_button_new();
	g_object_set_data(G_OBJECT(button), "btrc-item", GINT_TO_POINTER(item));
	bool icon = labelButton(button, label, symbol, NULL);
	gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(button), checked);
	g_signal_connect(button, "toggled", G_CALLBACK(onToolToggled), control);
	addItem(toolbar, item, button, icon);
}

void btrcShimToolbarAddMenu(BtrcShimControl* control, int item, const char* label, const char* symbol, BtrcShimMenu* menu) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	GtkWidget* button = btrcGtkMenuButton(menu, control);
	bool icon = labelButton(button, label, symbol, NULL);
	addItem(toolbar, item, button, icon);
}

void btrcShimToolbarAddSearch(BtrcShimControl* control, int item, const char* placeholder) {
	Toolbar* toolbar = toolbarOf(control);
	if (toolbar == NULL) { return; }
	GtkWidget* entry = gtk_search_entry_new();
	g_object_set_data(G_OBJECT(entry), "btrc-item", GINT_TO_POINTER(item));
	gtk_search_entry_set_placeholder_text(GTK_SEARCH_ENTRY(entry), placeholder == NULL || placeholder[0] == '\0' ? NULL : placeholder);
	gtk_accessible_update_property(GTK_ACCESSIBLE(entry), GTK_ACCESSIBLE_PROPERTY_LABEL, textOf(placeholder), -1);
	g_signal_connect(entry, "changed", G_CALLBACK(onToolSearch), control);
	addItem(toolbar, item, entry, false);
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
	ToolItem* entry = findItem(toolbar, item);
	if (entry == NULL || !GTK_IS_TOGGLE_BUTTON(entry->widget)) { return; }
	toolbar->silent = true;
	gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(entry->widget), checked);
	toolbar->silent = false;
}

void btrcShimToolbarFocusSearch(BtrcShimControl* control, int item) {
	ToolItem* entry = findItem(toolbarOf(control), item);
	if (entry != NULL && GTK_IS_SEARCH_ENTRY(entry->widget) && gtk_widget_is_sensitive(entry->widget)) {
		gtk_widget_grab_focus(entry->widget);
	}
}

void btrcShimToolbarSetSearchText(BtrcShimControl* control, int item, const char* text) {
	Toolbar* toolbar = toolbarOf(control);
	ToolItem* entry = findItem(toolbar, item);
	if (entry == NULL || !GTK_IS_SEARCH_ENTRY(entry->widget)) { return; }
	GtkEditable* field = GTK_EDITABLE(entry->widget);
	if (g_strcmp0(gtk_editable_get_text(field), textOf(text)) == 0) { return; }
	toolbar->silent = true;
	gtk_editable_set_text(field, textOf(text));
	toolbar->silent = false;
}

void btrcShimToolbarSetItemLabel(BtrcShimControl* control, int item, const char* label) {
	ToolItem* entry = findItem(toolbarOf(control), item);
	if (entry == NULL) { return; }
	if (GTK_IS_SEARCH_ENTRY(entry->widget)) {
		gtk_search_entry_set_placeholder_text(GTK_SEARCH_ENTRY(entry->widget), textOf(label));
		gtk_accessible_update_property(GTK_ACCESSIBLE(entry->widget), GTK_ACCESSIBLE_PROPERTY_LABEL, textOf(label), -1);
	} else if (entry->symbol) {
		gtk_widget_set_tooltip_text(entry->widget, textOf(label));
		gtk_accessible_update_property(GTK_ACCESSIBLE(entry->widget), GTK_ACCESSIBLE_PROPERTY_LABEL, textOf(label), -1);
	} else if (GTK_IS_MENU_BUTTON(entry->widget)) {
		gtk_menu_button_set_label(GTK_MENU_BUTTON(entry->widget), textOf(label));
	} else {
		gtk_button_set_label(GTK_BUTTON(entry->widget), textOf(label));
	}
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

typedef struct SplitItem {
	int item;
	int depth;
	GtkWidget* row;
} SplitItem;

static Split* splitOf(BtrcShimControl* control) { return recordOf(control, KIND_SPLIT); }

static void onSplitHostResized(Host* host) {
	Split* split = splitOf(host->view);
	if (split != NULL) { pushView(split->control, BTRC_SHIM_EVENT_SPLIT_RESIZED, host->index, 0, host->width, 0.0, 0, NULL); }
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
	for (int pane = 0; pane < split->panes; pane++) { reportHostFrame(split->hosts[pane]); }
	if (split->silent) { return; }
	int pane = object == G_OBJECT(split->outer) ? 0 : 2;
	bool collapsed = !adw_overlay_split_view_get_show_sidebar(ADW_OVERLAY_SPLIT_VIEW(object));
	pushView(split->control, BTRC_SHIM_EVENT_SPLIT_COLLAPSED, pane, collapsed ? 1 : 0, 0.0, 0.0, collapsed ? 1 : 0, NULL);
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
	double whole = (double)gtk_widget_get_width(GTK_WIDGET(view));
	adw_overlay_split_view_set_sidebar_width_unit(view, ADW_LENGTH_UNIT_PX);
	adw_overlay_split_view_set_min_sidebar_width(view, fmax(0.0, minimum));
	adw_overlay_split_view_set_max_sidebar_width(view, fmax(fmax(0.0, minimum), maximum));
	if (whole > 0.0 && preferred > 0.0) { adw_overlay_split_view_set_sidebar_width_fraction(view, fmin(1.0, preferred / whole)); }
}

void btrcShimSplitSetCollapsed(BtrcShimControl* control, int pane, bool collapsed) {
	Split* split = splitOf(control);
	AdwOverlaySplitView* view = split == NULL ? NULL : sidebarOf(split, pane);
	if (view == NULL) { return; }
	split->silent = true;
	adw_overlay_split_view_set_show_sidebar(view, !collapsed);
	split->silent = false;
	for (int index = 0; index < split->panes; index++) { reportHostFrame(split->hosts[index]); }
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
	pushView(split->control, BTRC_SHIM_EVENT_SPLIT_ITEM, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(row), "btrc-item")), 0, 0.0, 0.0, 0, NULL);
}

static SplitItem* findSplitItem(Split* split, int item) {
	for (guint index = 0; split->items != NULL && index < split->items->len; index++) {
		SplitItem* entry = &g_array_index(split->items, SplitItem, index);
		if (entry->item == item) { return entry; }
	}
	return NULL;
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
	SplitItem* above = parent < 0 ? NULL : findSplitItem(split, parent);
	GtkWidget* box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
	int depth = above == NULL ? 0 : above->depth + 1;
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
	/* A child goes after its parent's last descendant. */
	int position = -1;
	if (above != NULL) {
		position = gtk_list_box_row_get_index(GTK_LIST_BOX_ROW(above->row)) + 1;
		for (GtkListBoxRow* next = gtk_list_box_get_row_at_index(GTK_LIST_BOX(split->list), position); next != NULL; next = gtk_list_box_get_row_at_index(GTK_LIST_BOX(split->list), position)) {
			SplitItem* entry = findSplitItem(split, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(next), "btrc-item")));
			if (entry == NULL || entry->depth <= above->depth) { break; }
			position++;
		}
	}
	split->silent = true;
	gtk_list_box_insert(GTK_LIST_BOX(split->list), row, position);
	split->silent = false;
	SplitItem entry = {item, depth, row};
	g_array_append_val(split->items, entry);
}

void btrcShimSplitSelectItem(BtrcShimControl* control, int item) {
	Split* split = splitOf(control);
	SplitItem* entry = split == NULL ? NULL : findSplitItem(split, item);
	if (split == NULL || split->list == NULL) { return; }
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

typedef struct Cell {
	char* text;
	char* symbol;
	bool checked;
} Cell;

/* What BTRC handed over for one row. */
typedef struct RowCells {
	Cell* cells;
	int count;
	int depth;
	bool expandable;
	bool expanded;
	bool filled;
} RowCells;

typedef struct Column {
	int column;
	unsigned int flags;
	GtkColumnViewColumn* view;
} Column;

typedef struct Table {
	int kind;
	BtrcShimControl* control;
	bool outline;
	GtkWidget* scroller;
	GtkWidget* view;
	BtrcGtkRows* rows;
	GtkSelectionModel* selection;
	GArray* columns;
	/* Row number to RowCells, and to the cell widgets bound to it. */
	GHashTable* cells;
	GHashTable* bound;
	/* Rows bound without cells, and asked for already. */
	GtkBitset* wanted;
	GtkBitset* asked;
	guint asking;
	bool silent;
} Table;

static Table* tableOf(BtrcShimControl* control) { return recordOf(control, KIND_TABLE); }

static void clearCells(RowCells* row) {
	for (int index = 0; index < row->count; index++) {
		g_free(row->cells[index].text);
		g_free(row->cells[index].symbol);
	}
	g_free(row->cells);
	row->cells = NULL;
	row->count = 0;
	row->filled = false;
}

static void freeRowCells(gpointer data) {
	RowCells* row = data;
	clearCells(row);
	g_free(row);
}

static int columnIndex(Table* table, int column) {
	for (guint index = 0; index < table->columns->len; index++) {
		if (g_array_index(table->columns, Column, index).column == column) { return (int)index; }
	}
	return -1;
}

static RowCells* rowCells(Table* table, int row, bool create) {
	RowCells* cells = g_hash_table_lookup(table->cells, GINT_TO_POINTER(row));
	if (cells == NULL && create) {
		cells = g_new0(RowCells, 1);
		g_hash_table_insert(table->cells, GINT_TO_POINTER(row), cells);
	}
	return cells;
}

/* One cell's widgets: [expander] [symbol] text or check box. */
typedef struct CellView {
	Table* table;
	int column;
	int row;
	GtkWidget* box;
	GtkWidget* expander;
	GtkWidget* image;
	GtkWidget* text;
	GtkWidget* check;
	bool binding;
} CellView;

static gboolean askForRows(gpointer data) {
	Table* table = data;
	table->asking = 0;
	/* GTK can keep a focused row bound across a jump. Request separate
	 * runs so that the application never fills the gap between them. */
	while (!gtk_bitset_is_empty(table->wanted)) {
		guint first = gtk_bitset_get_minimum(table->wanted);
		guint end = first + 1;
		while (gtk_bitset_contains(table->wanted, end)) { end++; }
		gtk_bitset_remove_range(table->wanted, first, end - first);
		gtk_bitset_add_range(table->asked, first, end - first);
		pushView(table->control, BTRC_SHIM_EVENT_TABLE_VISIBLE, (int)first, (int)(end - first), 0.0, 0.0, 0, NULL);
	}
	return G_SOURCE_REMOVE;
}

static void wantRow(Table* table, int row) {
	if (gtk_bitset_contains(table->asked, (guint)row)) { return; }
	gtk_bitset_add(table->wanted, (guint)row);
	if (table->asking == 0) { table->asking = g_idle_add(askForRows, table); }
}

static void showCell(CellView* view) {
	Table* table = view->table;
	int at = columnIndex(table, view->column);
	RowCells* row = rowCells(table, view->row, false);
	const Cell* cell = row != NULL && row->filled && at >= 0 && at < row->count ? &row->cells[at] : NULL;
	unsigned int flags = at >= 0 ? g_array_index(table->columns, Column, at).flags : 0u;
	view->binding = true;
	if (view->expander != NULL) {
		int depth = row == NULL ? 0 : row->depth;
		gtk_widget_set_margin_start(view->box, 16 * depth);
		gtk_widget_set_opacity(view->expander, row != NULL && row->expandable ? 1.0 : 0.0);
		gtk_widget_set_sensitive(view->expander, row != NULL && row->expandable);
		gtk_button_set_icon_name(GTK_BUTTON(view->expander), row != NULL && row->expanded ? "pan-down-symbolic" : "pan-end-symbolic");
	}
	char* icon = cell == NULL ? NULL : iconName(cell->symbol);
	gtk_widget_set_visible(view->image, icon != NULL);
	if (icon != NULL) { gtk_image_set_from_icon_name(GTK_IMAGE(view->image), icon); }
	g_free(icon);
	if (flags & BTRC_SHIM_TABLE_CHECK_BOX) {
		gtk_check_button_set_active(GTK_CHECK_BUTTON(view->check), cell != NULL && cell->checked);
		gtk_widget_set_visible(view->text, cell != NULL && cell->text != NULL && cell->text[0] != '\0');
	}
	const char* text = cell == NULL ? "" : textOf(cell->text);
	if (GTK_IS_EDITABLE_LABEL(view->text)) { gtk_editable_set_text(GTK_EDITABLE(view->text), text); }
	else { gtk_label_set_text(GTK_LABEL(view->text), text); }
	view->binding = false;
}

static void onExpander(GtkButton* button, gpointer data) {
	CellView* view = data;
	RowCells* row = rowCells(view->table, view->row, false);
	(void)button;
	if (row == NULL || !row->expandable) { return; }
	pushView(view->table->control, BTRC_SHIM_EVENT_TABLE_EXPANDED, view->row, row->expanded ? 0 : 1, 0.0, 0.0, row->expanded ? 0 : 1, NULL);
}

static void onCheck(GtkCheckButton* button, gpointer data) {
	CellView* view = data;
	if (view->binding || view->row < 0) { return; }
	bool on = gtk_check_button_get_active(button);
	pushView(view->table->control, BTRC_SHIM_EVENT_TABLE_TOGGLED, view->row, view->column, 0.0, 0.0, on ? 1 : 0, NULL);
}

static void onEdited(GObject* label, GParamSpec* property, gpointer data) {
	CellView* view = data;
	(void)property;
	if (view->binding || view->row < 0 || gtk_editable_label_get_editing(GTK_EDITABLE_LABEL(label))) { return; }
	const char* text = gtk_editable_get_text(GTK_EDITABLE(label));
	RowCells* row = rowCells(view->table, view->row, false);
	int at = columnIndex(view->table, view->column);
	const char* was = row != NULL && at >= 0 && at < row->count ? textOf(row->cells[at].text) : "";
	if (strcmp(text, was) != 0) { pushView(view->table->control, BTRC_SHIM_EVENT_TABLE_EDITED, view->row, view->column, 0.0, 0.0, 0, text); }
}

static void setupCell(GtkSignalListItemFactory* factory, GtkListItem* item, gpointer data) {
	Table* table = g_object_get_data(G_OBJECT(factory), "btrc-table");
	CellView* view = g_new0(CellView, 1);
	view->table = table;
	view->column = GPOINTER_TO_INT(data);
	view->row = -1;
	int at = columnIndex(table, view->column);
	unsigned int flags = at >= 0 ? g_array_index(table->columns, Column, at).flags : 0u;
	view->box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
	if (table->outline && at == 0) {
		view->expander = gtk_button_new_from_icon_name("pan-end-symbolic");
		gtk_widget_add_css_class(view->expander, "flat");
		gtk_widget_set_focusable(view->expander, FALSE);
		g_signal_connect(view->expander, "clicked", G_CALLBACK(onExpander), view);
		gtk_box_append(GTK_BOX(view->box), view->expander);
	}
	if (flags & BTRC_SHIM_TABLE_CHECK_BOX) {
		view->check = gtk_check_button_new();
		g_signal_connect(view->check, "toggled", G_CALLBACK(onCheck), view);
		gtk_box_append(GTK_BOX(view->box), view->check);
	}
	view->image = gtk_image_new();
	gtk_widget_set_visible(view->image, FALSE);
	gtk_box_append(GTK_BOX(view->box), view->image);
	if (flags & BTRC_SHIM_TABLE_EDITABLE) {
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
	Table* table = view->table;
	view->row = (int)BTRC_GTK_ROW(gtk_list_item_get_item(item))->index;
	GPtrArray* views = g_hash_table_lookup(table->bound, GINT_TO_POINTER(view->row));
	if (views == NULL) {
		views = g_ptr_array_new();
		g_hash_table_insert(table->bound, GINT_TO_POINTER(view->row), views);
	}
	g_ptr_array_add(views, view);
	RowCells* row = rowCells(table, view->row, false);
	if (row == NULL || !row->filled) { wantRow(table, view->row); }
	showCell(view);
}

static void unbindCell(GtkSignalListItemFactory* factory, GtkListItem* item, gpointer data) {
	(void)factory;
	(void)data;
	CellView* view = g_object_get_data(G_OBJECT(gtk_list_item_get_child(item)), "btrc-cell");
	GPtrArray* views = g_hash_table_lookup(view->table->bound, GINT_TO_POINTER(view->row));
	if (views != NULL) {
		g_ptr_array_remove(views, view);
		if (views->len == 0) {
			Table* table = view->table;
			gpointer key = GINT_TO_POINTER(view->row);
			g_hash_table_remove(table->bound, key);
			gtk_bitset_remove(table->wanted, (guint)view->row);
			gtk_bitset_remove(table->asked, (guint)view->row);
			/* Only outline positions can outlive the bound widgets. */
			RowCells* row = rowCells(table, view->row, false);
			if (row != NULL && (row->depth || row->expandable || row->expanded)) { clearCells(row); }
			else { g_hash_table_remove(table->cells, key); }
		}
	}
	view->row = -1;
}

static void refreshRow(Table* table, int row) {
	GPtrArray* views = g_hash_table_lookup(table->bound, GINT_TO_POINTER(row));
	for (guint index = 0; views != NULL && index < views->len; index++) { showCell(g_ptr_array_index(views, index)); }
}

static void onTableSelection(GtkSelectionModel* model, guint position, guint count, gpointer data) {
	Table* table = tableOf(data);
	(void)model;
	(void)position;
	(void)count;
	if (table != NULL && !table->silent) { pushView(table->control, BTRC_SHIM_EVENT_TABLE_SELECTION, 0, 0, 0.0, 0.0, 0, NULL); }
}

static void onTableActivated(GtkColumnView* view, guint position, gpointer data) {
	(void)view;
	pushView(data, BTRC_SHIM_EVENT_TABLE_ACTIVATED, (int)position, 0, 0.0, 0.0, 0, NULL);
}

static void onTableSorted(GtkSorter* sorter, GtkSorterChange change, gpointer data) {
	Table* table = tableOf(data);
	(void)change;
	if (table == NULL || table->silent) { return; }
	GtkColumnViewColumn* primary = gtk_column_view_sorter_get_primary_sort_column(GTK_COLUMN_VIEW_SORTER(sorter));
	for (guint index = 0; primary != NULL && index < table->columns->len; index++) {
		const Column* column = &g_array_index(table->columns, Column, index);
		if (column->view != primary) { continue; }
		bool ascending = gtk_column_view_sorter_get_primary_sort_order(GTK_COLUMN_VIEW_SORTER(sorter)) == GTK_SORT_ASCENDING;
		pushView(table->control, BTRC_SHIM_EVENT_TABLE_SORT, column->column, ascending ? 1 : 0, 0.0, 0.0, ascending ? 1 : 0, NULL);
	}
}

static int keepOrder(gconstpointer first, gconstpointer second, gpointer data) {
	(void)first;
	(void)second;
	(void)data;
	return GTK_ORDERING_EQUAL;
}

static void releaseTable(void* state) {
	Table* table = state;
	if (table->asking != 0) { g_source_remove(table->asking); }
	g_signal_handlers_disconnect_by_data(table->selection, table->control);
	g_signal_handlers_disconnect_by_data(gtk_column_view_get_sorter(GTK_COLUMN_VIEW(table->view)), table->control);
	g_signal_handlers_disconnect_by_data(table->view, table->control);
	gtk_column_view_set_model(GTK_COLUMN_VIEW(table->view), NULL);
	g_object_unref(table->selection);
	g_object_unref(table->rows);
	g_array_unref(table->columns);
	g_hash_table_unref(table->cells);
	g_hash_table_unref(table->bound);
	gtk_bitset_unref(table->wanted);
	gtk_bitset_unref(table->asked);
	g_free(table);
}

BtrcShimControl* btrcShimTableCreate(unsigned int id, bool outline) {
	Table* table = g_new0(Table, 1);
	table->kind = KIND_TABLE;
	table->outline = outline;
	table->rows = g_object_new(BTRC_GTK_TYPE_ROWS, NULL);
	table->selection = GTK_SELECTION_MODEL(gtk_multi_selection_new(G_LIST_MODEL(g_object_ref(table->rows))));
	table->columns = g_array_new(FALSE, TRUE, sizeof(Column));
	table->cells = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, freeRowCells);
	table->bound = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, (GDestroyNotify)g_ptr_array_unref);
	table->wanted = gtk_bitset_new_empty();
	table->asked = gtk_bitset_new_empty();
	table->view = gtk_column_view_new(GTK_SELECTION_MODEL(g_object_ref(table->selection)));
	gtk_column_view_set_show_column_separators(GTK_COLUMN_VIEW(table->view), FALSE);
	table->scroller = gtk_scrolled_window_new();
	gtk_scrolled_window_set_child(GTK_SCROLLED_WINDOW(table->scroller), table->view);
	table->control = btrcGtkControlNew(id, table->scroller);
	if (table->control == NULL) {
		g_object_unref(table->selection);
		g_object_unref(table->rows);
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
	Column entry = {column, flags, NULL};
	g_array_append_val(table->columns, entry);
	GtkListItemFactory* factory = gtk_signal_list_item_factory_new();
	g_object_set_data(G_OBJECT(factory), "btrc-table", table);
	g_signal_connect(factory, "setup", G_CALLBACK(setupCell), GINT_TO_POINTER(column));
	g_signal_connect(factory, "bind", G_CALLBACK(bindCell), NULL);
	g_signal_connect(factory, "unbind", G_CALLBACK(unbindCell), NULL);
	GtkColumnViewColumn* view = gtk_column_view_column_new(textOf(title), factory);
	gtk_column_view_column_set_resizable(view, (flags & BTRC_SHIM_TABLE_RESIZABLE) != 0);
	if (width > 0.0) { gtk_column_view_column_set_fixed_width(view, (int)(width + 0.5)); }
	else { gtk_column_view_column_set_expand(view, TRUE); }
	if (flags & BTRC_SHIM_TABLE_SORTABLE) {
		GtkSorter* sorter = GTK_SORTER(gtk_custom_sorter_new(keepOrder, NULL, NULL));
		gtk_column_view_column_set_sorter(view, sorter);
		g_object_unref(sorter);
	}
	g_array_index(table->columns, Column, table->columns->len - 1).view = view;
	gtk_column_view_append_column(GTK_COLUMN_VIEW(table->view), view);
	g_object_unref(view);
}

void btrcShimTableSetRowCount(BtrcShimControl* control, int rows) {
	Table* table = tableOf(control);
	if (table == NULL || rows < 0) { return; }
	guint was = table->rows->count;
	if ((guint)rows == was) { return; }
	GHashTableIter iterator;
	gpointer key = NULL;
	g_hash_table_iter_init(&iterator, table->cells);
	while (g_hash_table_iter_next(&iterator, &key, NULL)) {
		if (GPOINTER_TO_INT(key) >= rows) { g_hash_table_iter_remove(&iterator); }
	}
	if ((guint)rows < was) {
		gtk_bitset_remove_range(table->wanted, (guint)rows, was - (guint)rows);
		gtk_bitset_remove_range(table->asked, (guint)rows, was - (guint)rows);
	}
	table->rows->count = (guint)rows;
	table->silent = true;
	if ((guint)rows > was) { g_list_model_items_changed(G_LIST_MODEL(table->rows), was, 0, (guint)rows - was); }
	else { g_list_model_items_changed(G_LIST_MODEL(table->rows), (guint)rows, was - (guint)rows, 0); }
	table->silent = false;
}

void btrcShimTableSetCell(BtrcShimControl* control, int row, int column, const char* text, const char* symbol, bool checked) {
	Table* table = tableOf(control);
	int at = table == NULL ? -1 : columnIndex(table, column);
	if (at < 0 || row < 0 || (guint)row >= table->rows->count) { return; }
	if (!g_hash_table_contains(table->bound, GINT_TO_POINTER(row))) { return; }
	RowCells* cells = rowCells(table, row, true);
	if (cells->count < (int)table->columns->len) {
		cells->cells = g_renew(Cell, cells->cells, table->columns->len);
		memset(cells->cells + cells->count, 0, sizeof(Cell) * (table->columns->len - (guint)cells->count));
		cells->count = (int)table->columns->len;
	}
	Cell* cell = &cells->cells[at];
	g_free(cell->text);
	g_free(cell->symbol);
	cell->text = g_strdup(textOf(text));
	cell->symbol = symbol == NULL || symbol[0] == '\0' ? NULL : g_strdup(symbol);
	cell->checked = checked;
	cells->filled = true;
	gtk_bitset_remove(table->asked, (guint)row);
	gtk_bitset_remove(table->wanted, (guint)row);
	refreshRow(table, row);
}

/* The rows' cells are forgotten, and those on screen asked for again. */
void btrcShimTableReloadRows(BtrcShimControl* control, int first, int count) {
	Table* table = tableOf(control);
	if (table == NULL || count <= 0) { return; }
	GHashTableIter iterator;
	gpointer key = NULL;
	g_hash_table_iter_init(&iterator, table->bound);
	while (g_hash_table_iter_next(&iterator, &key, NULL)) {
		int row = GPOINTER_TO_INT(key);
		if (row < first || row >= (long long)first + count) { continue; }
		RowCells* cells = rowCells(table, row, false);
		if (cells != NULL && cells->filled) {
			clearCells(cells);
			refreshRow(table, row);
		}
		gtk_bitset_remove(table->asked, (guint)row);
		wantRow(table, row);
	}
}

void btrcShimTableSetOutline(BtrcShimControl* control, int row, int depth, bool expandable, bool expanded) {
	Table* table = tableOf(control);
	if (table == NULL || row < 0 || (guint)row >= table->rows->count) { return; }
	RowCells* cells = rowCells(table, row, true);
	cells->depth = MAX(depth, 0);
	cells->expandable = expandable;
	cells->expanded = expanded;
	refreshRow(table, row);
}

void btrcShimTableSetSelection(BtrcShimControl* control, int first, int count, bool extend) {
	Table* table = tableOf(control);
	if (table == NULL) { return; }
	table->silent = true;
	if (count <= 0) {
		if (!extend) { gtk_selection_model_unselect_all(table->selection); }
	} else if (first >= 0) {
		gtk_selection_model_select_range(table->selection, (guint)first, (guint)count, !extend);
	}
	table->silent = false;
}

int btrcShimTableSelectedCount(BtrcShimControl* control) {
	Table* table = tableOf(control);
	if (table == NULL) { return 0; }
	GtkBitset* selected = gtk_selection_model_get_selection(table->selection);
	int count = (int)gtk_bitset_get_size(selected);
	gtk_bitset_unref(selected);
	return count;
}

int btrcShimTableSelected(BtrcShimControl* control, int index) {
	Table* table = tableOf(control);
	if (table == NULL || index < 0) { return -1; }
	GtkBitset* selected = gtk_selection_model_get_selection(table->selection);
	int row = (guint64)index < gtk_bitset_get_size(selected) ? (int)gtk_bitset_get_nth(selected, (guint)index) : -1;
	gtk_bitset_unref(selected);
	return row;
}

void btrcShimTableScrollToRow(BtrcShimControl* control, int row) {
	Table* table = tableOf(control);
	if (table != NULL && row >= 0 && (guint)row < table->rows->count) { gtk_column_view_scroll_to(GTK_COLUMN_VIEW(table->view), (guint)row, NULL, GTK_LIST_SCROLL_NONE, NULL); }
}

void btrcShimTableSetSort(BtrcShimControl* control, int column, bool ascending) {
	Table* table = tableOf(control);
	int at = table == NULL ? -1 : columnIndex(table, column);
	if (table == NULL) { return; }
	table->silent = true;
	gtk_column_view_sort_by_column(GTK_COLUMN_VIEW(table->view), at < 0 ? NULL : g_array_index(table->columns, Column, at).view, ascending ? GTK_SORT_ASCENDING : GTK_SORT_DESCENDING);
	table->silent = false;
}

/* Popovers: a GtkPopover holding the host, pointing at the anchor's frame
 * or a rectangle of the window. Its parent is the window's content, which
 * outlives any anchor. */

typedef struct Popover {
	int kind;
	BtrcShimControl* control;
	GtkWidget* popover;
	Host* host;
	/* Set while the program closes it, which reports nothing. */
	bool closing;
} Popover;

static Popover* popoverOf(BtrcShimControl* control) { return recordOf(control, KIND_POPOVER); }

static void onPopoverClosed(GtkPopover* widget, gpointer data) {
	Popover* popover = popoverOf(data);
	(void)widget;
	if (popover == NULL || popover->closing) { return; }
	pushView(popover->control, BTRC_SHIM_EVENT_POPOVER_CLOSED, 1, 0, 0.0, 0.0, 0, NULL);
}

static void releasePopover(void* state) {
	Popover* popover = state;
	g_signal_handlers_disconnect_by_data(popover->popover, popover->control);
	popover->closing = true;
	gtk_popover_popdown(GTK_POPOVER(popover->popover));
	if (gtk_widget_get_parent(popover->popover) != NULL) { gtk_widget_unparent(popover->popover); }
	hostFree(popover->host);
	g_free(popover);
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
	popover->closing = true;
	gtk_popover_popdown(GTK_POPOVER(popover->popover));
	popover->closing = false;
	if (gtk_widget_get_parent(popover->popover) != owner->content) {
		if (gtk_widget_get_parent(popover->popover) != NULL) { gtk_widget_unparent(popover->popover); }
		gtk_widget_set_parent(popover->popover, owner->content);
	}
	btrcGtkControlSetWindow(control, owner);
	GdkRectangle pointing = {(int)floor(area.origin.x), (int)floor(area.origin.y), MAX(1, (int)ceil(area.size.width)), MAX(1, (int)ceil(area.size.height))};
	gtk_popover_set_pointing_to(GTK_POPOVER(popover->popover), &pointing);
	bool rightToLeft = gtk_widget_get_direction(owner->content) == GTK_TEXT_DIR_RTL;
	GtkPositionType position = GTK_POS_BOTTOM;
	if (edge == BTRC_SHIM_EDGE_TOP) { position = GTK_POS_TOP; }
	else if (edge == BTRC_SHIM_EDGE_LEADING) { position = rightToLeft ? GTK_POS_RIGHT : GTK_POS_LEFT; }
	else if (edge == BTRC_SHIM_EDGE_TRAILING) { position = rightToLeft ? GTK_POS_LEFT : GTK_POS_RIGHT; }
	gtk_popover_set_position(GTK_POPOVER(popover->popover), position);
	gtk_popover_popup(GTK_POPOVER(popover->popover));
	return true;
}

void btrcShimPopoverClose(BtrcShimControl* control) {
	Popover* popover = popoverOf(control);
	if (popover == NULL) { return; }
	popover->closing = true;
	gtk_popover_popdown(GTK_POPOVER(popover->popover));
	popover->closing = false;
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
	if (dialog == NULL || !dialog->shown) { return; }
	dialog->shown = false;
	int button = BTRC_SHIM_DIALOG_CLOSE;
	if (strcmp(response, "primary") == 0) { button = BTRC_SHIM_DIALOG_PRIMARY; }
	else if (strcmp(response, "secondary") == 0) { button = BTRC_SHIM_DIALOG_SECONDARY; }
	pushView(dialog->control, BTRC_SHIM_EVENT_DIALOG_CLOSED, button, 0, 0.0, 0.0, 0, NULL);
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

static const char* const dialogResponses[] = {"close", "secondary", "primary"};

/* Forcing a close during libadwaita's opening animation can leave that
 * alert unable to take keys. On the next show, keep the host and its
 * controls and give them a fresh alert. Disconnect the old one first so
 * a late close cannot dismiss the new presentation. */
static void renewDialog(Dialog* dialog) {
	AdwAlertDialog* old = ADW_ALERT_DIALOG(dialog->dialog);
	AdwAlertDialog* next = ADW_ALERT_DIALOG(adw_alert_dialog_new(adw_alert_dialog_get_heading(old), NULL));
	for (size_t index = 0; index < G_N_ELEMENTS(dialogResponses); index++) {
		const char* id = dialogResponses[index];
		if (!adw_alert_dialog_has_response(old, id)) { continue; }
		adw_alert_dialog_add_response(next, id, adw_alert_dialog_get_response_label(old, id));
		adw_alert_dialog_set_response_appearance(next, id, adw_alert_dialog_get_response_appearance(old, id));
	}
	adw_alert_dialog_set_default_response(next, adw_alert_dialog_get_default_response(old));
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
	AdwAlertDialog* alert = ADW_ALERT_DIALOG(dialog->dialog);
	for (size_t index = 0; index < G_N_ELEMENTS(dialogResponses); index++) {
		const char* id = dialogResponses[index];
		if (adw_alert_dialog_has_response(alert, id)) { adw_alert_dialog_remove_response(alert, id); }
	}
	if (close != NULL) { adw_alert_dialog_add_response(alert, "close", close); }
	if (secondary != NULL) { adw_alert_dialog_add_response(alert, "secondary", secondary); }
	if (primary != NULL) {
		adw_alert_dialog_add_response(alert, "primary", primary);
		adw_alert_dialog_set_response_appearance(alert, "primary", ADW_RESPONSE_SUGGESTED);
	}
	const char* chosen = defaultButton == BTRC_SHIM_DIALOG_PRIMARY ? "primary" :
		defaultButton == BTRC_SHIM_DIALOG_SECONDARY ? "secondary" : defaultButton == BTRC_SHIM_DIALOG_CLOSE ? "close" : NULL;
	adw_alert_dialog_set_default_response(alert, chosen != NULL && adw_alert_dialog_has_response(alert, chosen) ? chosen : NULL);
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

typedef struct Tab {
	int tab;
	Host* host;
	char* title;
	char* icon;
	bool closable;
} Tab;

typedef struct Tabs {
	int kind;
	BtrcShimControl* control;
	int style;
	GtkWidget* box;
	GtkWidget* view;
	GtkWidget* bar;
	GtkWidget* add;
	GPtrArray* tabs;
	bool silent;
	bool removing;
} Tabs;

static Tabs* tabsOf(BtrcShimControl* control) { return recordOf(control, KIND_TABS); }

static void reportTabHosts(Tabs* tabs) {
	if (tabs == NULL) { return; }
	for (guint index = 0; index < tabs->tabs->len; index++) {
		Tab* tab = g_ptr_array_index(tabs->tabs, index);
		reportHostFrame(tab->host);
	}
}

static bool resolveHostFrame(Host* host, int width, int height, GtkWidget** reference, int* exposed) {
	Split* split = splitOf(host->view);
	if (split != NULL) {
		*reference = windowAlive(split->window) ? split->window->content : NULL;
		AdwOverlaySplitView* sidebar = sidebarOf(split, host->index);
		bool shown = sidebar == NULL || adw_overlay_split_view_get_show_sidebar(sidebar);
		*exposed = (shown && gtk_widget_get_mapped(host->canvas) && width > 0 && height > 0) ? 1 : -1;
		return true;
	}
	Tabs* tabs = tabsOf(host->view);
	if (tabs != NULL) {
		*reference = tabs->box;
		GtkWidget* current = NULL;
		if (tabs->style == BTRC_SHIM_TABS_DOCUMENTS) {
			AdwTabPage* page = adw_tab_view_get_selected_page(ADW_TAB_VIEW(tabs->view));
			current = page == NULL ? NULL : adw_tab_page_get_child(page);
		} else {
			current = adw_view_stack_get_visible_child(ADW_VIEW_STACK(tabs->view));
		}
		*exposed = (current == host->canvas && gtk_widget_get_mapped(host->canvas) && width > 0 && height > 0) ? 1 : -1;
		return true;
	}
	return false;
}

static void reportSiblingHosts(Host* host) {
	Split* split = splitOf(host->view);
	if (split != NULL) {
		for (int pane = 0; pane < split->panes; pane++) {
			if (split->hosts[pane] != NULL && split->hosts[pane] != host) { reportHostFrame(split->hosts[pane]); }
		}
		return;
	}
	Tabs* tabs = tabsOf(host->view);
	if (tabs != NULL) {
		for (guint index = 0; index < tabs->tabs->len; index++) {
			Tab* tab = g_ptr_array_index(tabs->tabs, index);
			if (tab->host != host) { reportHostFrame(tab->host); }
		}
	}
}

static Tab* tabOfHost(Tabs* tabs, GtkWidget* canvas, guint* at) {
	for (guint index = 0; index < tabs->tabs->len; index++) {
		Tab* tab = g_ptr_array_index(tabs->tabs, index);
		if (tab->host->canvas == canvas) {
			if (at != NULL) { *at = index; }
			return tab;
		}
	}
	return NULL;
}

static Tab* findTab(Tabs* tabs, int number, guint* at) {
	for (guint index = 0; tabs != NULL && index < tabs->tabs->len; index++) {
		Tab* tab = g_ptr_array_index(tabs->tabs, index);
		if (tab->tab == number) {
			if (at != NULL) { *at = index; }
			return tab;
		}
	}
	return NULL;
}

static void freeTab(gpointer data) {
	Tab* tab = data;
	hostFree(tab->host);
	g_free(tab->title);
	g_free(tab->icon);
	g_free(tab);
}

static void onTabSelected(GObject* object, GParamSpec* property, gpointer data) {
	Tabs* tabs = tabsOf(data);
	(void)property;
	if (tabs == NULL) { return; }
	reportTabHosts(tabs);
	if (tabs->silent) { return; }
	GtkWidget* child = NULL;
	if (tabs->style == BTRC_SHIM_TABS_DOCUMENTS) {
		AdwTabPage* page = adw_tab_view_get_selected_page(ADW_TAB_VIEW(object));
		child = page == NULL ? NULL : adw_tab_page_get_child(page);
	} else {
		child = adw_view_stack_get_visible_child(ADW_VIEW_STACK(object));
	}
	Tab* tab = child == NULL ? NULL : tabOfHost(tabs, child, NULL);
	if (tab != NULL) { pushView(tabs->control, BTRC_SHIM_EVENT_TAB_SELECTED, tab->tab, 0, 0.0, 0.0, 0, NULL); }
}

/* A person's close asks BTRC, which removes the tab or keeps it. */
static gboolean onClosePage(AdwTabView* view, AdwTabPage* page, gpointer data) {
	Tabs* tabs = tabsOf(data);
	if (tabs == NULL || tabs->removing) {
		adw_tab_view_close_page_finish(view, page, TRUE);
		return GDK_EVENT_STOP;
	}
	Tab* tab = tabOfHost(tabs, adw_tab_page_get_child(page), NULL);
	adw_tab_view_close_page_finish(view, page, FALSE);
	if (tab != NULL && tab->closable) { pushView(tabs->control, BTRC_SHIM_EVENT_TAB_CLOSE_REQUESTED, tab->tab, 0, 0.0, 0.0, 0, NULL); }
	return GDK_EVENT_STOP;
}

static void onPageReordered(AdwTabView* view, AdwTabPage* page, int position, gpointer data) {
	Tabs* tabs = tabsOf(data);
	(void)view;
	guint at = 0;
	Tab* tab = tabs == NULL ? NULL : tabOfHost(tabs, adw_tab_page_get_child(page), &at);
	if (tab == NULL) { return; }
	g_ptr_array_steal_index(tabs->tabs, at);
	g_ptr_array_insert(tabs->tabs, position, tab);
	pushView(tabs->control, BTRC_SHIM_EVENT_TAB_MOVED, tab->tab, position, 0.0, 0.0, 0, NULL);
}

static void onAddTab(GtkButton* button, gpointer data) {
	(void)button;
	pushView(data, BTRC_SHIM_EVENT_TAB_ADD_REQUESTED, 0, 0, 0.0, 0.0, 0, NULL);
}

static void releaseTabs(void* state) {
	Tabs* tabs = state;
	g_signal_handlers_disconnect_by_data(tabs->view, tabs->control);
	tabs->removing = true;
	g_ptr_array_unref(tabs->tabs);
	g_free(tabs);
}

BtrcShimControl* btrcShimTabsCreate(unsigned int id, int style) {
	Tabs* tabs = g_new0(Tabs, 1);
	tabs->kind = KIND_TABS;
	tabs->style = style == BTRC_SHIM_TABS_PAGES ? BTRC_SHIM_TABS_PAGES : BTRC_SHIM_TABS_DOCUMENTS;
	tabs->tabs = g_ptr_array_new_with_free_func(freeTab);
	tabs->box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
	if (tabs->style == BTRC_SHIM_TABS_DOCUMENTS) {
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
		g_ptr_array_unref(tabs->tabs);
		g_free(tabs);
		return NULL;
	}
	btrcGtkControlOnDestroy(tabs->control, releaseTabs, tabs);
	if (tabs->style == BTRC_SHIM_TABS_DOCUMENTS) {
		g_signal_connect(tabs->view, "notify::selected-page", G_CALLBACK(onTabSelected), tabs->control);
		g_signal_connect(tabs->view, "close-page", G_CALLBACK(onClosePage), tabs->control);
		g_signal_connect(tabs->view, "page-reordered", G_CALLBACK(onPageReordered), tabs->control);
	} else {
		g_signal_connect(tabs->view, "notify::visible-child", G_CALLBACK(onTabSelected), tabs->control);
	}
	return tabs->control;
}

static void addPage(Tabs* tabs, Tab* tab) {
	AdwViewStackPage* page = adw_view_stack_add_titled(ADW_VIEW_STACK(tabs->view), tab->host->canvas, NULL, tab->title);
	if (tab->icon != NULL) { adw_view_stack_page_set_icon_name(page, tab->icon); }
}

BtrcShimControl* btrcShimTabsInsert(BtrcShimControl* control, int index, int number, const char* label, const char* symbol, bool closable) {
	Tabs* tabs = tabsOf(control);
	if (tabs == NULL || findTab(tabs, number, NULL) != NULL) { return NULL; }
	Tab* tab = g_new0(Tab, 1);
	tab->tab = number;
	tab->title = g_strdup(textOf(label));
	tab->icon = iconName(symbol);
	tab->closable = closable;
	tab->host = hostNew(control, number);
	if (tab->host == NULL) {
		g_free(tab->title);
		g_free(tab->icon);
		g_free(tab);
		return NULL;
	}
	int count = (int)tabs->tabs->len;
	int position = index < 0 || index > count ? count : index;
	tabs->silent = true;
	if (tabs->style == BTRC_SHIM_TABS_DOCUMENTS) {
		AdwTabPage* page = adw_tab_view_insert(ADW_TAB_VIEW(tabs->view), tab->host->canvas, position);
		adw_tab_page_set_title(page, tab->title);
		if (tab->icon != NULL) {
			GIcon* icon = g_themed_icon_new(tab->icon);
			adw_tab_page_set_icon(page, icon);
			g_object_unref(icon);
		}
	} else {
		/* The stack only appends: the pages after the place come off and go back on. */
		for (int at = position; at < count; at++) {
			Tab* later = g_ptr_array_index(tabs->tabs, at);
			g_object_ref(later->host->canvas);
			adw_view_stack_remove(ADW_VIEW_STACK(tabs->view), later->host->canvas);
		}
		addPage(tabs, tab);
		for (int at = position; at < count; at++) {
			Tab* later = g_ptr_array_index(tabs->tabs, at);
			addPage(tabs, later);
			g_object_unref(later->host->canvas);
		}
	}
	g_ptr_array_insert(tabs->tabs, position, tab);
	tabs->silent = false;
	reportTabHosts(tabs);
	return tab->host->control;
}

void btrcShimTabsRemove(BtrcShimControl* control, int number) {
	Tabs* tabs = tabsOf(control);
	guint at = 0;
	Tab* tab = findTab(tabs, number, &at);
	if (tab == NULL) { return; }
	tabs->silent = true;
	if (tabs->style == BTRC_SHIM_TABS_DOCUMENTS) {
		AdwTabPage* page = adw_tab_view_get_page(ADW_TAB_VIEW(tabs->view), tab->host->canvas);
		tabs->removing = true;
		adw_tab_view_close_page(ADW_TAB_VIEW(tabs->view), page);
		tabs->removing = false;
	} else {
		adw_view_stack_remove(ADW_VIEW_STACK(tabs->view), tab->host->canvas);
	}
	g_ptr_array_remove_index(tabs->tabs, at);
	tabs->silent = false;
	reportTabHosts(tabs);
	redrawWindow(btrcGtkControlWindow(control));
}

void btrcShimTabsSelect(BtrcShimControl* control, int number) {
	Tabs* tabs = tabsOf(control);
	Tab* tab = findTab(tabs, number, NULL);
	if (tab == NULL) { return; }
	tabs->silent = true;
	if (tabs->style == BTRC_SHIM_TABS_DOCUMENTS) { adw_tab_view_set_selected_page(ADW_TAB_VIEW(tabs->view), adw_tab_view_get_page(ADW_TAB_VIEW(tabs->view), tab->host->canvas)); }
	else { adw_view_stack_set_visible_child(ADW_VIEW_STACK(tabs->view), tab->host->canvas); }
	tabs->silent = false;
	BtrcShimWindow* window = btrcGtkControlWindow(control);
	if (windowAlive(window)) { btrcGtkCanvasSettle(window->content); }
	reportTabHosts(tabs);
	redrawWindow(window);
}

void btrcShimTabsSetLabel(BtrcShimControl* control, int number, const char* label) {
	Tabs* tabs = tabsOf(control);
	Tab* tab = findTab(tabs, number, NULL);
	if (tab == NULL) { return; }
	g_free(tab->title);
	tab->title = g_strdup(textOf(label));
	if (tabs->style == BTRC_SHIM_TABS_DOCUMENTS) { adw_tab_page_set_title(adw_tab_view_get_page(ADW_TAB_VIEW(tabs->view), tab->host->canvas), tab->title); }
	else { adw_view_stack_page_set_title(adw_view_stack_get_page(ADW_VIEW_STACK(tabs->view), tab->host->canvas), tab->title); }
}

void btrcShimTabsSetAddButton(BtrcShimControl* control, bool shown) {
	Tabs* tabs = tabsOf(control);
	if (tabs == NULL || tabs->style != BTRC_SHIM_TABS_DOCUMENTS) { return; }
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
