/* Inspect only this window's widget tree. The test never moves a pointer. */
#include "Toolkits/GTK/Gtk.h"

int toolkitFrameTarget(BtrcShimWindow* window, int x, int y) {
	GtkWidget* canvas = window->content;
	if (!gtk_widget_get_mapped(canvas)) { return -1; }
	GtkWidget* target = gtk_widget_pick(canvas, x, y, GTK_PICK_DEFAULT);
	if (target == canvas || (GTK_IS_BOX(target) && gtk_widget_get_parent(target) == canvas)) { return 0; }
	for (; target != NULL && target != canvas; target = gtk_widget_get_parent(target)) {
		if (GTK_IS_BUTTON(target)) { return 1; }
	}
	return -1;
}
