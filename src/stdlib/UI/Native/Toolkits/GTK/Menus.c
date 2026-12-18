/* btrc-native-justification: abi — the GTK toolkit module fills the shim's C function table and connects GObject signals through type-erased GCallback, and [[native.toolkits]] builds only native sources, so it stays a dlopen'd C library that hosts without GTK can skip. */
/* Menus as GNOME has them: the application's menu bar is the primary menu
 * behind the header bar's menu button, and a context menu is a
 * GtkPopoverMenu at the pointer. Both are GMenu models whose items are
 * actions; choosing one queues BTRC_SHIM_EVENT_MENU_CHOSEN (Menu.h). */
#include "Gtk.h"

static BtrcShimMenu* applicationBar;
static void connectAction(void* action, void* choice);
static GdkModifierType gdkModifiersOf(unsigned int modifiers);
static unsigned long connectPopup(BtrcShimWindow* window, void* popover, void* context, int x, int y);
static void refreshMenuBars(void);

static guint namedKey(const char* name) {
	guint keyval = gdk_keyval_from_name(name);
	return keyval == GDK_KEY_VoidSymbol ? 0 : keyval;
}

static GtkEventController* menuShortcuts(void) {
	GtkEventController* shortcuts = gtk_shortcut_controller_new();
	gtk_event_controller_set_propagation_phase(shortcuts, GTK_PHASE_CAPTURE);
	return shortcuts;
}

#include "GtkMenusPolicy.generated.h"

static void freeClosureData(gpointer data, GClosure* closure) {
	(void)closure;
	g_free(data);
}

static void onActivate(GSimpleAction* action, GVariant* parameter, gpointer data) {
	(void)action;
	(void)parameter;
	chooseMenuItem(data);
}

static GdkModifierType gdkModifiersOf(unsigned int modifiers) {
	GdkModifierType mask = 0;
	if (modifiers & BTRC_SHIM_MOD_SHIFT) { mask |= GDK_SHIFT_MASK; }
	if (modifiers & BTRC_SHIM_MOD_CTRL) { mask |= GDK_CONTROL_MASK; }
	if (modifiers & BTRC_SHIM_MOD_ALT) { mask |= GDK_ALT_MASK; }
	if (modifiers & BTRC_SHIM_MOD_GUI) { mask |= GDK_SUPER_MASK; }
	return mask;
}

static void connectAction(void* action, void* choice) {
	g_signal_connect_data(action, "activate", G_CALLBACK(onActivate), choice, freeClosureData, 0);
}

void btrcGtkAttachMenuBar(BtrcShimWindow* window) { attachMenuBar(window, applicationBar); }

static void refreshMenuBars(void) {
	for (GList* link = btrcGtkWindowList(); link != NULL; link = link->next) { btrcGtkAttachMenuBar(link->data); }
}

static gboolean afterClose(gpointer data) {
	closeMenuPopup(data);
	return G_SOURCE_REMOVE;
}

static void onPopupClosed(GtkPopover* popover, gpointer data) {
	(void)popover;
	g_idle_add(afterClose, retainedPopup(data));
}

static unsigned long connectPopup(BtrcShimWindow* window, void* popover, void* context, int x, int y) {
	gtk_widget_set_parent(popover, window->content);
	gtk_popover_set_has_arrow(GTK_POPOVER(popover), FALSE);
	gtk_widget_set_halign(popover, GTK_ALIGN_START);
	GdkRectangle at = {x, y, 1, 1};
	gtk_popover_set_pointing_to(GTK_POPOVER(popover), &at);
	gtk_popover_set_position(GTK_POPOVER(popover), GTK_POS_BOTTOM);
	return g_signal_connect_data(popover, "closed", G_CALLBACK(onPopupClosed), context, freeClosureData, 0);
}

bool btrcShimMenuPresent(BtrcShimMenu* tree, BtrcShimWindow* window, double x, double y) {
	return presentMenu(tree, &applicationBar, window, x, y);
}

void btrcShimMenuDismiss(BtrcShimMenu* tree) { dismissMenu(tree, &applicationBar); }

/* A toolbar's menu: the tree as it is each time the button opens it. GTK
 * asks for the popup only while the button has none, so the model goes
 * once the menu has closed and its choice, which follows the close, is in. */
static gboolean forgetButtonMenu(gpointer data) {
	GtkMenuButton* button = data;
	gtk_menu_button_set_menu_model(button, NULL);
	g_object_unref(button);
	return G_SOURCE_REMOVE;
}

static void onButtonMenuClosed(GtkPopover* popover, gpointer data) {
	(void)popover;
	g_idle_add(forgetButtonMenu, g_object_ref(data));
}

static void buildButtonMenu(GtkMenuButton* button, gpointer data) {
	GtkPopover* popover = buttonPopup(button, data);
	if (popover != NULL) { g_signal_connect_object(popover, "closed", G_CALLBACK(onButtonMenuClosed), button, 0); }
}

GtkWidget* btrcGtkMenuButton(BtrcShimMenu* tree, BtrcShimControl* owner) {
	GtkWidget* button = gtk_menu_button_new();
	g_object_set_data(G_OBJECT(button), "btrc-owner", owner);
	if (tree != NULL) { gtk_menu_button_set_create_popup_func(GTK_MENU_BUTTON(button), buildButtonMenu, tree, NULL); }
	return button;
}
