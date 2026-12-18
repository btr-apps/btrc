/* btrc-native-justification: abi — the GTK toolkit module fills the shim's C function table and connects GObject signals through type-erased GCallback, and [[native.toolkits]] builds only native sources, so it stays a dlopen'd C library that hosts without GTK can skip. */
/* Alerts and file choosers: libadwaita's alert dialog, attached to its
 * window as GNOME shows one, and GTK's file dialog, which goes through the
 * desktop portal where there is one. An alert runs the loop until it is
 * answered, as the shim's contract says; a file dialog is a transaction BTRC
 * polls. */
#include "Gtk.h"
#include "../../Shim/FolderDialogAdapter.h"

struct Answer;
static void chooseAlert(GtkWidget* window, AdwAlertDialog* dialog, struct Answer* answer);
static void startChooser(GtkWindow* parent, GtkFileDialog* chooser, BtrcShimFileDialog* dialog);
static GListStore* fileFilterStore(void) { return g_list_store_new(GTK_TYPE_FILE_FILTER); }
#include "GtkDialogsPolicy.generated.h"

static void onChosen(GObject* source, GAsyncResult* result, gpointer data) {
	Answer* answer = data;
	answer->response = g_strdup(adw_alert_dialog_choose_finish(ADW_ALERT_DIALOG(source), result));
	answer->done = true;
}

static void chooseAlert(GtkWidget* window, AdwAlertDialog* dialog, Answer* answer) {
	adw_alert_dialog_choose(dialog, window, NULL, onChosen, answer);
}

void btrcShimWindowShowMessage(BtrcShimWindow* window, const char* title, const char* message) {
	showAlert(window == NULL ? NULL : window->window, title, message);
}

int btrcShimWindowConfirm(BtrcShimWindow* window, const char* title, const char* message, const char* packedButtons, int count) {
	return confirmAlert(window == NULL ? NULL : window->window, title, message, packedButtons, count);
}

char* btrcShimWindowPrompt(BtrcShimWindow* window, const char* title, const char* message, const char* defaultValue, const char* placeholder, const char* confirmLabel, const char* cancelLabel) {
	return promptAlert(window == NULL ? NULL : window->window, title, message, defaultValue, placeholder, confirmLabel, cancelLabel, ADW_RESPONSE_SUGGESTED);
}

static void onFilesChosen(GObject* source, GAsyncResult* result, gpointer data) {
	BtrcShimFileDialog* dialog = data;
	GtkFileDialog* chooser = GTK_FILE_DIALOG(source);
	GError* error = NULL;
	GListModel* files = NULL;
	GFile* file = NULL;
	switch (dialog->mode) {
	case OPEN_FILE: file = gtk_file_dialog_open_finish(chooser, result, &error); break;
	case OPEN_FILES: files = gtk_file_dialog_open_multiple_finish(chooser, result, &error); break;
	case OPEN_DIRECTORY: file = gtk_file_dialog_select_folder_finish(chooser, result, &error); break;
	case OPEN_DIRECTORIES: files = gtk_file_dialog_select_multiple_folders_finish(chooser, result, &error); break;
	default: file = gtk_file_dialog_save_finish(chooser, result, &error); break;
	}
	finishChooser(dialog, file, files, error != NULL && g_error_matches(error, GTK_DIALOG_ERROR, GTK_DIALOG_ERROR_DISMISSED),
	              error == NULL ? NULL : error->message);
	g_clear_error(&error);
}

static void startChooser(GtkWindow* parent, GtkFileDialog* chooser, BtrcShimFileDialog* dialog) {
	switch (dialog->mode) {
	case OPEN_FILE: gtk_file_dialog_open(chooser, parent, NULL, onFilesChosen, dialog); break;
	case OPEN_FILES: gtk_file_dialog_open_multiple(chooser, parent, NULL, onFilesChosen, dialog); break;
	case OPEN_DIRECTORY: gtk_file_dialog_select_folder(chooser, parent, NULL, onFilesChosen, dialog); break;
	case OPEN_DIRECTORIES: gtk_file_dialog_select_multiple_folders(chooser, parent, NULL, onFilesChosen, dialog); break;
	default: gtk_file_dialog_save(chooser, parent, NULL, onFilesChosen, dialog); break;
	}
}

BtrcShimFileDialog* btrcShimFileDialogOpen(BtrcShimWindow* window, int mode, const char* title, const char* initialDirectory, const char* defaultName, const char* filters, bool canCreateDirectories) {
	(void)canCreateDirectories;
	return openChooser(window == NULL ? NULL : GTK_WINDOW(window->window), mode, title, initialDirectory, defaultName, filters);
}

int btrcShimFileDialogState(BtrcShimFileDialog* dialog) { return dialog == NULL ? 3 : dialog->state; }

int btrcShimFileDialogPathCount(const BtrcShimFileDialog* dialog) { return dialog == NULL ? 0 : dialog->count; }

const char* btrcShimFileDialogPathAt(const BtrcShimFileDialog* dialog, int index) {
	return chooserPath(dialog, index);
}

void btrcShimFileDialogRelease(BtrcShimFileDialog* dialog) {
	releaseDialog(dialog);
}
