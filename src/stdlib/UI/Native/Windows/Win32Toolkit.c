/* The Win32 common-controls toolkit as a shim provider table
 * (Shim/ShimToolkit.h): the toolkit linked into every Windows program. */
#include "../Shim/ShimBuiltinNames.h"
#include "../Shim/ShimToolkit.h"

extern const BtrcShimToolkit btrcShimBuiltinToolkit;

#define BTRC_SHIM_ENTRY(type, function, member, parameters, arguments) .member = function,
#define BTRC_SHIM_ENTRY_VOID(function, member, parameters, arguments) .member = function,

static const BtrcShimCoreFamily core = {.size = sizeof(BtrcShimCoreFamily), BTRC_SHIM_CORE(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimControlsFamily controls = {.size = sizeof(BtrcShimControlsFamily), BTRC_SHIM_CONTROLS(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimSurfaceFamily surface = {.size = sizeof(BtrcShimSurfaceFamily), BTRC_SHIM_SURFACE(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimCanvasFamily canvas = {.size = sizeof(BtrcShimCanvasFamily), BTRC_SHIM_CANVAS(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimSharedFrameFamily sharedFrame = {.size = sizeof(BtrcShimSharedFrameFamily), BTRC_SHIM_SHARED_FRAME(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimAccessibilityFamily accessibility = {.size = sizeof(BtrcShimAccessibilityFamily), BTRC_SHIM_ACCESSIBILITY(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimHostFamily host = {.size = sizeof(BtrcShimHostFamily), BTRC_SHIM_HOST(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimToolbarFamily toolbar = {.size = sizeof(BtrcShimToolbarFamily), BTRC_SHIM_TOOLBAR(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimToolbarSearchFamily toolbarSearch = {.size = sizeof(BtrcShimToolbarSearchFamily), BTRC_SHIM_TOOLBAR_SEARCH(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimToolbarFocusFamily toolbarFocus = {.size = sizeof(BtrcShimToolbarFocusFamily), BTRC_SHIM_TOOLBAR_FOCUS(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimSplitFamily split = {.size = sizeof(BtrcShimSplitFamily), BTRC_SHIM_SPLIT(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimTableFamily table = {.size = sizeof(BtrcShimTableFamily), BTRC_SHIM_TABLE(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimPopoverFamily popover = {.size = sizeof(BtrcShimPopoverFamily), BTRC_SHIM_POPOVER(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimDialogFamily dialog = {.size = sizeof(BtrcShimDialogFamily), BTRC_SHIM_DIALOG(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimTabsFamily tabs = {.size = sizeof(BtrcShimTabsFamily), BTRC_SHIM_TABS(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimBackdropFamily backdrop = {.size = sizeof(BtrcShimBackdropFamily), BTRC_SHIM_BACKDROP(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimAccessibilityHooksFamily accessibilityHooks = {.size = sizeof(BtrcShimAccessibilityHooksFamily), BTRC_SHIM_ACCESSIBILITY_HOOKS(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimChildSurfaceFamily childSurface = {.size = sizeof(BtrcShimChildSurfaceFamily), BTRC_SHIM_CHILD_SURFACE(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimSwitchFamily switches = {.size = sizeof(BtrcShimSwitchFamily), BTRC_SHIM_SWITCH(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimPictureCropFamily pictureCrop = {.size = sizeof(BtrcShimPictureCropFamily), BTRC_SHIM_PICTURE_CROP(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimSegmentedFamily segmented = {.size = sizeof(BtrcShimSegmentedFamily), BTRC_SHIM_SEGMENTED(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};

/* Win32 is part of every Windows installation. */
static bool probe(char* reason, unsigned int reasonSize) {
	(void)reason;
	(void)reasonSize;
	return true;
}

const BtrcShimToolkit btrcShimBuiltinToolkit = {
	.size = sizeof(BtrcShimToolkit),
	.abiVersion = BTRC_SHIM_TOOLKIT_ABI,
	.name = "win32",
	.probe = probe,
	.core = &core,
	.controls = &controls,
	.surface = &surface,
	.canvas = &canvas,
	.material = NULL,
	.sharedFrame = &sharedFrame,
	.accessibility = &accessibility,
	.host = &host,
	.toolbar = &toolbar,
	.split = &split,
	.table = &table,
	.popover = &popover,
	.dialog = &dialog,
	.tabs = &tabs,
	.backdrop = &backdrop,
	.accessibilityHooks = &accessibilityHooks,
	.childSurface = &childSurface,
	.switches = &switches,
	.pictureCrop = &pictureCrop,
	.segmented = &segmented,
	.toolbarSearch = &toolbarSearch,
	.toolbarFocus = &toolbarFocus,
};
