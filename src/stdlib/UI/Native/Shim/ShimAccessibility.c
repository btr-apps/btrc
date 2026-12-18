/* btrc-native-justification: abi — implements part of the shim's C contract for a platform's toolkit table. */
/* ShimAccessibilityPolicy.btrc owns the store and public entry points.
 * This translation unit provides the event-loop storage and module ABI.
 *
 * Where a platform has several toolkits (Linux and Windows), this builds into
 * the linked-in one, so its definitions take the btrcShimBuiltin names the
 * dispatcher forwards to. It calls the publishing hooks by their own names,
 * which the dispatcher forwards to the chosen toolkit: the linked-in one, or
 * a module that publishes through this store (BtrcShimHostServices). */
#if !defined(BTRC_SHIM_DISPATCHED) && (defined(_WIN32) || (defined(__linux__) && !defined(__ANDROID__)))
#define BTRC_SHIM_DISPATCHED 1
#endif
#if BTRC_SHIM_DISPATCHED
#include "ShimBuiltinNames.h"
#undef btrcShimAccessibilityPublished
#undef btrcShimAccessibilitySpeak
#undef btrcShimAccessibilityPushAction
#undef btrcShimAccessibilityPlatformCount
#undef btrcShimAccessibilityPlatformRead
#undef btrcShimAccessibilityPlatformPerform
#undef btrcShimAccessibilityPlatformKeyAt
#include "ShimToolkit.h"
#endif
#include "ShimAccessibility.h"
#include <stdlib.h>
#include <string.h>

static struct BtrcAccessStore* accessStore(void);
#include "ShimAccessibilityPolicy.generated.h"

static BtrcAccessStore* accessStore(void) {
	static BtrcAccessStore state;
	return &state;
}

#if BTRC_SHIM_DISPATCHED
/* The store as the host services offer it to toolkit modules: its own
 * members, and a platform name and text input that a module replaces. */
static const char* storePlatformName(void) { return "none"; }
static bool storeDeliverText(BtrcShimWindow* window, const char* text) {
	(void)window;
	(void)text;
	return false;
}
static bool storeDeliverComposition(BtrcShimWindow* window, const char* text, int start, int length) {
	(void)window;
	(void)text;
	(void)start;
	(void)length;
	return false;
}
static bool storeDeliverCommand(BtrcShimWindow* window, const char* name) {
	(void)window;
	(void)name;
	return false;
}
static bool storeDeliverKey(BtrcShimWindow* window, const char* characters, int keyCode) {
	(void)window;
	(void)characters;
	(void)keyCode;
	return false;
}
static double storeTextInputCaret(BtrcShimWindow* window, int component) {
	(void)window;
	(void)component;
	return 0.0;
}

static const BtrcShimAccessibilityFamily store = {
	.size = sizeof(BtrcShimAccessibilityFamily),
	.accessibilityBegin = btrcShimAccessibilityBegin,
	.accessibilityAdd = btrcShimAccessibilityAdd,
	.accessibilityCommit = btrcShimAccessibilityCommit,
	.accessibilityAnnounce = btrcShimAccessibilityAnnounce,
	.accessibilityRemove = btrcShimAccessibilityRemove,
	.accessibilityPlatformName = storePlatformName,
	.accessibilityExposedCount = btrcShimAccessibilityExposedCount,
	.accessibilityRead = btrcShimAccessibilityRead,
	.accessibilityReadRole = btrcShimAccessibilityReadRole,
	.accessibilityReadSubrole = btrcShimAccessibilityReadSubrole,
	.accessibilityReadLabel = btrcShimAccessibilityReadLabel,
	.accessibilityReadValue = btrcShimAccessibilityReadValue,
	.accessibilityReadDepth = btrcShimAccessibilityReadDepth,
	.accessibilityReadEnabled = btrcShimAccessibilityReadEnabled,
	.accessibilityReadFocused = btrcShimAccessibilityReadFocused,
	.accessibilityReadX = btrcShimAccessibilityReadX,
	.accessibilityReadY = btrcShimAccessibilityReadY,
	.accessibilityReadWidth = btrcShimAccessibilityReadWidth,
	.accessibilityReadHeight = btrcShimAccessibilityReadHeight,
	.accessibilityPerform = btrcShimAccessibilityPerform,
	.accessibilityKeyAt = btrcShimAccessibilityKeyAt,
	.windowDeliverText = storeDeliverText,
	.windowDeliverComposition = storeDeliverComposition,
	.windowDeliverCommand = storeDeliverCommand,
	.windowDeliverKey = storeDeliverKey,
	.windowTextInputCaret = storeTextInputCaret,
	.textInputPlatformName = storePlatformName,
};

const BtrcShimHostServices btrcShimHostServices = {
	.size = sizeof(BtrcShimHostServices),
	.store = &store,
	.accessibleViews = btrcShimAccessibleViews,
	.accessibleViewOf = btrcShimAccessibleViewOf,
	.accessibleNode = btrcShimAccessibleNode,
	.accessibleHit = btrcShimAccessibleHit,
	.accessibleTakes = btrcShimAccessibleTakes,
	.accessibilityForget = btrcShimAccessibilityForget,
	.textBytes = btrcShimTextBytes,
	.textCharacters = btrcShimTextCharacters,
};
#endif
