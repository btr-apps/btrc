/* btrc-native-justification: abi — implements part of the shim's C contract for a platform's toolkit table. */
/* Toolkit selection (ShimSelection.h) where the shim has exactly one
 * toolkit, linked in: UIKit on iOS and iPadOS, the framework's views on
 * Android. Choosing it by name succeeds; any other name is unavailable. */
#include "Shim.h"
#include "ShimSelection.h"
#include <stdio.h>
#include <string.h>

#if defined(__ANDROID__)
#define BTRC_SHIM_ONLY_TOOLKIT "android"
#else
#define BTRC_SHIM_ONLY_TOOLKIT "uikit"
#endif

static bool chosen = false;
static char lastError[256];

/* Mobile toolkits take pictures through btrcShimWindowShowPicture. */
bool btrcShimWindowShowColor(BtrcShimWindow* window, int width, int height, int red, int green, int blue, int alpha) {
	(void)window;
	(void)width;
	(void)height;
	(void)red;
	(void)green;
	(void)blue;
	(void)alpha;
	return false;
}

bool btrcShimToolkitUse(const char* name) {
	lastError[0] = '\0';
	if (name != NULL && strcmp(name, BTRC_SHIM_ONLY_TOOLKIT) == 0) {
		chosen = true;
		return true;
	}
	snprintf(lastError, sizeof lastError, "only the %s toolkit exists on this platform", BTRC_SHIM_ONLY_TOOLKIT);
	return false;
}

const char* btrcShimToolkitName(void) { return chosen ? BTRC_SHIM_ONLY_TOOLKIT : ""; }

const char* btrcShimToolkitBuiltin(void) { return BTRC_SHIM_ONLY_TOOLKIT; }

const char* btrcShimToolkitError(void) { return lastError; }

bool btrcShimToolkitHas(const char* family) {
	if (!chosen || family == NULL) { return false; }
	if (strcmp(family, "canvas") == 0 || strcmp(family, "material") == 0 || strcmp(family, "sharedFrame") == 0 || strcmp(family, "accessibility") == 0 || strcmp(family, "switch") == 0 || strcmp(family, "pictureCrop") == 0 || strcmp(family, "segmented") == 0) { return true; }
#if defined(__ANDROID__)
	/* The composite views (ShimViews.h), in Android/AndroidViews.c. */
	static const char* const composites[] = {"host", "toolbar", "toolbarSearch", "toolbarFocus", "split", "table", "popover", "dialog", "tabs", "backdrop"};
	for (size_t index = 0; index < sizeof composites / sizeof composites[0]; index++) {
		if (strcmp(family, composites[index]) == 0) { return true; }
	}
	return false;
#else
	return strcmp(family, "list") == 0;
#endif
}
