/* The WinUI 3 toolkit module, btrc-toolkit-winui.dll (../../Shim/ShimToolkit.h).
 *
 * Its window system is Win32's, compiled into the module: windows, events,
 * menus, dialogs, clipboard, the canvas, the shared frame, the composite
 * views, and UI Automation and the input method for drawn content are the
 * Win32 toolkit's. Its controls are WinUI 3 elements, each in a XAML island
 * of its own (WinUIControls.c), and a SwapChainPanel shows drawn content
 * (WinUISurface.c). The probe starts the Windows
 * Runtime, checks the metadata reader on Windows.Foundation, bootstraps the
 * Windows App Runtime, resolves every interface the toolkit calls and
 * starts XAML; any failure names its cause, and automatic selection goes on
 * to win32. */
#include "../../Shim/ShimBuiltinNames.h"
#include "../../Shim/ShimToolkit.h"
#include "WinUIPrivate.h"
#include "WinUIControls.h"
#include <stdio.h>

static char failure[512];

/* The probe takes the path the start takes, so it cannot pass and the start
 * then fail: it bootstraps the runtime and starts XAML on this thread (the
 * dispatcher queue, the application, the XAML manager and the control
 * styles). The program chooses the toolkit and starts it on one thread
 * (ShimToolkits.choose, then btrcShimInit), and the start reuses what the
 * probe made. */
static bool probe(char* reason, unsigned int reasonSize) {
	if (!btrcRtStart(reason, reasonSize) || !btrcRtSelfTest(reason, reasonSize) || !btrcXamlBootstrap(reason, reasonSize)) { return false; }
	if (!btrcRtResolve("Microsoft.", reason, reasonSize) || !btrcRtResolve("Windows.Foundation.", reason, reasonSize)) {
		btrcXamlBootstrapShutdown();
		return false;
	}
	/* XAML makes windows of its own, so the awareness Win32's start sets
	 * comes first. */
	if (!SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) && !AreDpiAwarenessContextsEqual(GetThreadDpiAwarenessContext(), DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)) {
		(void)snprintf(reason, reasonSize, "the process already chose a DPI awareness other than per-monitor v2");
		return false;
	}
	return btrcXamlStart(reason, reasonSize);
}

/* Win32's start on the thread XAML started on. */
static bool start(void) {
	if (!btrcShimInit()) { return false; }
	if (!btrcXamlStart(failure, sizeof failure)) {
		btrcWinFail(failure);
		return false;
	}
	return true;
}

#define BTRC_SHIM_ENTRY(type, function, member, parameters, arguments) .member = function,
#define BTRC_SHIM_ENTRY_VOID(function, member, parameters, arguments) .member = function,

/* The GPU view's surface: a SwapChainPanel (WinUISurface.c), else Win32's
 * DirectComposition visual when the panel cannot be made. */
static bool surfaceSource(BtrcShimWindow* window, BtrcGpuSurfaceSource* source) { return btrcXamlWindowSurfaceSource(window, source) || btrcShimWindowSurfaceSource(window, source); }

static BtrcShimCoreFamily core = {.size = sizeof(BtrcShimCoreFamily), BTRC_SHIM_CORE(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimSurfaceFamily surface = {.size = sizeof(BtrcShimSurfaceFamily), .windowSurfaceSource = surfaceSource};
static const BtrcShimCanvasFamily canvas = {.size = sizeof(BtrcShimCanvasFamily), BTRC_SHIM_CANVAS(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};
static const BtrcShimSharedFrameFamily sharedFrame = {.size = sizeof(BtrcShimSharedFrameFamily), BTRC_SHIM_SHARED_FRAME(BTRC_SHIM_ENTRY, BTRC_SHIM_ENTRY_VOID)};

static const BtrcShimControlsFamily controls = {
	.size = sizeof(BtrcShimControlsFamily),
	.controlDestroy = btrcShimControlDestroy,
	.controlSetEnabled = btrcXamlControlSetEnabled,
	.controlSetToolTip = btrcXamlControlSetToolTip,
	.controlSetAccessibilityLabel = btrcXamlControlSetAccessibilityLabel,
	.controlFocus = btrcXamlControlFocus,
	.controlSetFont = btrcXamlControlSetFont,
	.controlNaturalWidth = btrcXamlControlNaturalWidth,
	.controlNaturalHeight = btrcXamlControlNaturalHeight,
	.controlNaturalHeightFor = btrcXamlControlNaturalHeightFor,
	.windowBeginPlacement = btrcShimWindowBeginPlacement,
	.windowPlace = btrcShimWindowPlace,
	.windowPlaceHole = btrcShimWindowPlaceHole,
	.windowEndPlacement = btrcShimWindowEndPlacement,
	.windowDrawControls = btrcXamlWindowDrawControls,
	.buttonCreate = btrcXamlButtonCreate,
	.buttonSetTitle = btrcXamlButtonSetTitle,
	.buttonSetCentered = btrcXamlButtonSetCentered,
	.buttonBeginSymbol = btrcXamlButtonBeginSymbol,
	.buttonSymbolLine = btrcXamlButtonSymbolLine,
	.buttonSymbolTriangle = btrcXamlButtonSymbolTriangle,
	.buttonSymbolRectangle = btrcXamlButtonSymbolRectangle,
	.buttonSymbolCircle = btrcXamlButtonSymbolCircle,
	.buttonSetBordered = btrcXamlButtonSetBordered,
	.buttonSetSelected = btrcXamlButtonSetSelected,
	.buttonSetTransparent = btrcXamlButtonSetTransparent,
	.buttonSetRole = btrcXamlButtonSetRole,
	.labelCreate = btrcXamlLabelCreate,
	.labelSetText = btrcXamlLabelSetText,
	.labelSetSecondary = btrcXamlLabelSetSecondary,
	.labelSetCentered = btrcXamlLabelSetCentered,
	.labelSetWrapping = btrcXamlLabelSetWrapping,
	.labelSetMonospacedDigits = btrcXamlLabelSetMonospacedDigits,
	.labelSetColor = btrcXamlLabelSetColor,
	.labelSetAlignment = btrcXamlLabelSetAlignment,
	.spinnerCreate = btrcXamlSpinnerCreate,
	.spinnerSetRunning = btrcXamlSpinnerSetRunning,
	.spinnerSetColor = btrcXamlSpinnerSetColor,
	.levelCreate = btrcXamlLevelCreate,
	.levelSetValue = btrcXamlLevelSetValue,
	.sliderCreate = btrcXamlSliderCreate,
	.sliderSet = btrcXamlSliderSet,
	.sliderSetAccentColor = btrcXamlSliderSetAccentColor,
	.sliderSetTrackColor = btrcXamlSliderSetTrackColor,
	.selectCreate = btrcXamlSelectCreate,
	.selectClear = btrcXamlSelectClear,
	.selectAppend = btrcXamlSelectAppend,
	.selectShow = btrcXamlSelectShow,
	.selectDismiss = btrcXamlSelectDismiss,
	.selectNaturalWidth = btrcXamlSelectNaturalWidth,
	.textCreate = btrcXamlTextCreate,
	.textSet = btrcXamlTextSet,
	.textSetPlaceholder = btrcXamlTextSetPlaceholder,
	.textSetAlignment = btrcXamlTextSetAlignment,
	.textSetBorderless = btrcXamlTextSetBorderless,
	.pictureCreate = btrcXamlPictureCreate,
	.pictureSet = btrcXamlPictureSet,
	.fillCreate = btrcXamlFillCreate,
	.fillSet = btrcXamlFillSet,
	.fillSetBorder = btrcXamlFillSetBorder,
	.scrollbarCreate = btrcXamlScrollbarCreate,
	.scrollbarSet = btrcXamlScrollbarSet,
};

/* The composite views are Win32's for now (Win32Views.c): a XAML control
 * sits in a Win32 host as it sits in a window, each in an island of its
 * own. */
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
static const BtrcShimSwitchFamily switches = {
	.size = sizeof(BtrcShimSwitchFamily),
	.switchCreate = btrcXamlSwitchCreate,
	.switchSet = btrcXamlSwitchSet,
};
static const BtrcShimPictureCropFamily pictureCrop = {
	.size = sizeof(BtrcShimPictureCropFamily),
	.pictureSetSourceRect = btrcXamlPictureSetSourceRect,
};
static const BtrcShimSegmentedFamily segmented = {
	.size = sizeof(BtrcShimSegmentedFamily),
	.segmentedCreate = btrcXamlSegmentedCreate,
	.segmentedClear = btrcXamlSegmentedClear,
	.segmentedAppend = btrcXamlSegmentedAppend,
	.segmentedSetSelected = btrcXamlSegmentedSetSelected,
	.segmentedSetSegmentIcon = btrcXamlSegmentedSetSegmentIcon,
	.segmentedSetSegmentEnabled = btrcXamlSegmentedSetSegmentEnabled,
};

static void connect(const BtrcShimHostServices* services);

static BtrcShimToolkit toolkit = {
	.size = sizeof(BtrcShimToolkit),
	.abiVersion = BTRC_SHIM_TOOLKIT_ABI,
	.name = "winui",
	.probe = probe,
	.core = &core,
	.controls = &controls,
	.surface = &surface,
	.canvas = &canvas,
	/* A material sits beneath the drawn content, which on Windows is a
	 * Vulkan swap chain in a child window that cannot show it through. */
	.material = NULL,
	.sharedFrame = &sharedFrame,
	/* Set by connect when the program has an element store. */
	.accessibility = NULL,
	.host = &host,
	.toolbar = &toolbar,
	.split = &split,
	.table = &table,
	.popover = &popover,
	.dialog = &dialog,
	.tabs = &tabs,
	.backdrop = &backdrop,
	.accessibilityHooks = &accessibilityHooks,
	.connect = connect,
	.web = &btrcShimBuiltinWeb,
	.childSurface = &childSurface,
	.switches = &switches,
	.pictureCrop = &pictureCrop,
	.segmented = &segmented,
	.toolbarSearch = &toolbarSearch,
	.toolbarFocus = &toolbarFocus,
};

/* Drawn accessibility answers from the module's windows over the program's
 * element store (WinUIAccessibility.c). */
static void connect(const BtrcShimHostServices* services) { toolkit.accessibility = btrcWinUIConnect(services); }

BTRC_SHIM_TOOLKIT_EXPORT const BtrcShimToolkit* btrcShimToolkitEntry(unsigned int abiVersion);

const BtrcShimToolkit* btrcShimToolkitEntry(unsigned int abiVersion) {
	if (abiVersion != BTRC_SHIM_TOOLKIT_ABI) { return NULL; }
	core.init = start;
	return &toolkit;
}
