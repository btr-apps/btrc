/* btrc-native-justification: abi — the shim's C contract, which every platform toolkit implements and the BTRC providers bind. */
#ifndef BTRC_SHIM_FOLDER_DIALOG_ADAPTER_H
#define BTRC_SHIM_FOLDER_DIALOG_ADAPTER_H

#include "Shim.h"

/* Toolkit ABI v1 reserves four folder operations. Keep their slots and
 * opaque handles for existing clients, backed by one file dialog. */
BtrcShimFolderDialog* btrcShimFolderDialogOpen(BtrcShimWindow* window, const char* initialDirectory, const char* title) {
	return (BtrcShimFolderDialog*)btrcShimFileDialogOpen(window, 3, title, initialDirectory, "", "", true);
}

int btrcShimFolderDialogState(BtrcShimFolderDialog* dialog) {
	int state = btrcShimFileDialogState((BtrcShimFileDialog*)dialog);
	return state == 4 ? 3 : state;
}

const char* btrcShimFolderDialogPath(const BtrcShimFolderDialog* dialog) {
	return btrcShimFileDialogPathAt((const BtrcShimFileDialog*)dialog, 0);
}

void btrcShimFolderDialogRelease(BtrcShimFolderDialog* dialog) {
	btrcShimFileDialogRelease((BtrcShimFileDialog*)dialog);
}

#endif
