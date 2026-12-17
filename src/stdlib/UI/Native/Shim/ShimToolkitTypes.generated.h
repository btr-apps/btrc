#ifdef BTRC_SHIM_RENAME_BUILTINS
#define btrcShimInit btrcShimBuiltinInit
#define btrcShimError btrcShimBuiltinError
#define btrcShimSetDarkAppearance btrcShimBuiltinSetDarkAppearance
#define btrcShimSetLiveResizeCallback btrcShimBuiltinSetLiveResizeCallback
#define btrcShimIsMainThread btrcShimBuiltinIsMainThread
#define btrcShimTicksNS btrcShimBuiltinTicksNS
#define btrcShimWindowCreate btrcShimBuiltinWindowCreate
#define btrcShimWindowDestroy btrcShimBuiltinWindowDestroy
#define btrcShimWindowId btrcShimBuiltinWindowId
#define btrcShimWindowShow btrcShimBuiltinWindowShow
#define btrcShimWindowPresentSheet btrcShimBuiltinWindowPresentSheet
#define btrcShimWindowHide btrcShimBuiltinWindowHide
#define btrcShimWindowIsHidden btrcShimBuiltinWindowIsHidden
#define btrcShimWindowIsMinimized btrcShimBuiltinWindowIsMinimized
#define btrcShimWindowSetTitle btrcShimBuiltinWindowSetTitle
#define btrcShimWindowSetSize btrcShimBuiltinWindowSetSize
#define btrcShimWindowSetMinimumSize btrcShimBuiltinWindowSetMinimumSize
#define btrcShimWindowSetDarkAppearance btrcShimBuiltinWindowSetDarkAppearance
#define btrcShimWindowInheritAppearance btrcShimBuiltinWindowInheritAppearance
#define btrcShimWindowWidth btrcShimBuiltinWindowWidth
#define btrcShimWindowHeight btrcShimBuiltinWindowHeight
#define btrcShimWindowPixelWidth btrcShimBuiltinWindowPixelWidth
#define btrcShimWindowPixelHeight btrcShimBuiltinWindowPixelHeight
#define btrcShimWindowPixelDensity btrcShimBuiltinWindowPixelDensity
#define btrcShimWindowRefreshRateMillihertz btrcShimBuiltinWindowRefreshRateMillihertz
#define btrcShimWindowDisplayId btrcShimBuiltinWindowDisplayId
#define btrcShimWindowSafeAreaInsets btrcShimBuiltinWindowSafeAreaInsets
#define btrcShimInputModality btrcShimBuiltinInputModality
#define btrcShimWindowSetDisplayFrameActive btrcShimBuiltinWindowSetDisplayFrameActive
#define btrcShimWindowSetCursor btrcShimBuiltinWindowSetCursor
#define btrcShimWindowSetPixelCursor btrcShimBuiltinWindowSetPixelCursor
#define btrcShimWindowSupportsMode btrcShimBuiltinWindowSupportsMode
#define btrcShimWindowRequestMode btrcShimBuiltinWindowRequestMode
#define btrcShimWindowModeActive btrcShimBuiltinWindowModeActive
#define btrcShimWindowShowMessage btrcShimBuiltinWindowShowMessage
#define btrcShimWindowConfirm btrcShimBuiltinWindowConfirm
#define btrcShimWindowPrompt btrcShimBuiltinWindowPrompt
#define btrcShimWindowBeginBatchUpdates btrcShimBuiltinWindowBeginBatchUpdates
#define btrcShimWindowEndBatchUpdates btrcShimBuiltinWindowEndBatchUpdates
#define btrcShimWindowSetExtendedDynamicRange btrcShimBuiltinWindowSetExtendedDynamicRange
#define btrcShimWindowCurrentEdrHeadroom btrcShimBuiltinWindowCurrentEdrHeadroom
#define btrcShimWindowPotentialEdrHeadroom btrcShimBuiltinWindowPotentialEdrHeadroom
#define btrcShimWindowSetColorSpace btrcShimBuiltinWindowSetColorSpace
#define btrcShimWindowSupportsSoftware btrcShimBuiltinWindowSupportsSoftware
#define btrcShimWindowShowsPictures btrcShimBuiltinWindowShowsPictures
#define btrcShimWindowShowPicture btrcShimBuiltinWindowShowPicture
#define btrcShimWindowStartTextInput btrcShimBuiltinWindowStartTextInput
#define btrcShimWindowStopTextInput btrcShimBuiltinWindowStopTextInput
#define btrcShimWindowTextInputActive btrcShimBuiltinWindowTextInputActive
#define btrcShimWindowClearComposition btrcShimBuiltinWindowClearComposition
#define btrcShimWindowSetTextInputArea btrcShimBuiltinWindowSetTextInputArea
#define btrcShimHasMenuBar btrcShimBuiltinHasMenuBar
#define btrcShimHasContextMenus btrcShimBuiltinHasContextMenus
#define btrcShimMenuPresent btrcShimBuiltinMenuPresent
#define btrcShimModState btrcShimBuiltinModState
#define btrcShimTouchCapability btrcShimBuiltinTouchCapability
#define btrcShimTouchLimitation btrcShimBuiltinTouchLimitation
#define btrcShimSetClipboardText btrcShimBuiltinSetClipboardText
#define btrcShimHasClipboardText btrcShimBuiltinHasClipboardText
#define btrcShimRasterizeText btrcShimBuiltinRasterizeText
#define btrcShimFreePixels btrcShimBuiltinFreePixels
#define btrcShimGetClipboardText btrcShimBuiltinGetClipboardText
#define btrcShimFree btrcShimBuiltinFree
#define btrcShimPollEvent btrcShimBuiltinPollEvent
#define btrcShimWaitEvent btrcShimBuiltinWaitEvent
#define btrcShimPushWake btrcShimBuiltinPushWake
#define btrcShimApplicationActivate btrcShimBuiltinApplicationActivate
#define btrcShimFolderDialogOpen btrcShimBuiltinFolderDialogOpen
#define btrcShimFolderDialogState btrcShimBuiltinFolderDialogState
#define btrcShimFolderDialogPath btrcShimBuiltinFolderDialogPath
#define btrcShimFolderDialogRelease btrcShimBuiltinFolderDialogRelease
#define btrcShimFileDialogOpen btrcShimBuiltinFileDialogOpen
#define btrcShimFileDialogState btrcShimBuiltinFileDialogState
#define btrcShimFileDialogPathCount btrcShimBuiltinFileDialogPathCount
#define btrcShimFileDialogPathAt btrcShimBuiltinFileDialogPathAt
#define btrcShimFileDialogRelease btrcShimBuiltinFileDialogRelease
#define btrcShimAutomationDisplay btrcShimBuiltinAutomationDisplay
#define btrcShimWindowNamed btrcShimBuiltinWindowNamed
#define btrcShimAutomationSerial btrcShimBuiltinAutomationSerial
#define btrcShimAutomationAwait btrcShimBuiltinAutomationAwait
#define btrcShimAutomationPointer btrcShimBuiltinAutomationPointer
#define btrcShimAutomationWindows btrcShimBuiltinAutomationWindows
#define btrcShimAutomationTextFocused btrcShimBuiltinAutomationTextFocused
#define btrcShimInjectClick btrcShimBuiltinInjectClick
#define btrcShimInjectDrag btrcShimBuiltinInjectDrag
#define btrcShimInjectScroll btrcShimBuiltinInjectScroll
#define btrcShimInjectTwoFingerSwipe btrcShimBuiltinInjectTwoFingerSwipe
#define btrcShimInjectPinch btrcShimBuiltinInjectPinch
#define btrcShimInjectKey btrcShimBuiltinInjectKey
#define btrcShimCaptureWindowRgba btrcShimBuiltinCaptureWindowRgba
#define btrcShimMenuDismiss btrcShimBuiltinMenuDismiss
#define btrcShimControlDestroy btrcShimBuiltinControlDestroy
#define btrcShimControlSetEnabled btrcShimBuiltinControlSetEnabled
#define btrcShimControlSetToolTip btrcShimBuiltinControlSetToolTip
#define btrcShimControlSetAccessibilityLabel btrcShimBuiltinControlSetAccessibilityLabel
#define btrcShimControlFocus btrcShimBuiltinControlFocus
#define btrcShimControlSetFont btrcShimBuiltinControlSetFont
#define btrcShimControlNaturalWidth btrcShimBuiltinControlNaturalWidth
#define btrcShimControlNaturalHeight btrcShimBuiltinControlNaturalHeight
#define btrcShimControlNaturalHeightFor btrcShimBuiltinControlNaturalHeightFor
#define btrcShimWindowBeginPlacement btrcShimBuiltinWindowBeginPlacement
#define btrcShimWindowPlace btrcShimBuiltinWindowPlace
#define btrcShimWindowPlaceHole btrcShimBuiltinWindowPlaceHole
#define btrcShimWindowEndPlacement btrcShimBuiltinWindowEndPlacement
#define btrcShimWindowDrawControls btrcShimBuiltinWindowDrawControls
#define btrcShimButtonCreate btrcShimBuiltinButtonCreate
#define btrcShimButtonSetTitle btrcShimBuiltinButtonSetTitle
#define btrcShimButtonSetCentered btrcShimBuiltinButtonSetCentered
#define btrcShimButtonBeginSymbol btrcShimBuiltinButtonBeginSymbol
#define btrcShimButtonSymbolLine btrcShimBuiltinButtonSymbolLine
#define btrcShimButtonSymbolTriangle btrcShimBuiltinButtonSymbolTriangle
#define btrcShimButtonSymbolRectangle btrcShimBuiltinButtonSymbolRectangle
#define btrcShimButtonSymbolCircle btrcShimBuiltinButtonSymbolCircle
#define btrcShimButtonSetBordered btrcShimBuiltinButtonSetBordered
#define btrcShimButtonSetSelected btrcShimBuiltinButtonSetSelected
#define btrcShimButtonSetTransparent btrcShimBuiltinButtonSetTransparent
#define btrcShimButtonSetRole btrcShimBuiltinButtonSetRole
#define btrcShimLabelCreate btrcShimBuiltinLabelCreate
#define btrcShimLabelSetText btrcShimBuiltinLabelSetText
#define btrcShimLabelSetSecondary btrcShimBuiltinLabelSetSecondary
#define btrcShimLabelSetCentered btrcShimBuiltinLabelSetCentered
#define btrcShimLabelSetWrapping btrcShimBuiltinLabelSetWrapping
#define btrcShimLabelSetMonospacedDigits btrcShimBuiltinLabelSetMonospacedDigits
#define btrcShimLabelSetColor btrcShimBuiltinLabelSetColor
#define btrcShimLabelSetAlignment btrcShimBuiltinLabelSetAlignment
#define btrcShimSpinnerCreate btrcShimBuiltinSpinnerCreate
#define btrcShimSpinnerSetRunning btrcShimBuiltinSpinnerSetRunning
#define btrcShimSpinnerSetColor btrcShimBuiltinSpinnerSetColor
#define btrcShimLevelCreate btrcShimBuiltinLevelCreate
#define btrcShimLevelSetValue btrcShimBuiltinLevelSetValue
#define btrcShimSliderCreate btrcShimBuiltinSliderCreate
#define btrcShimSliderSet btrcShimBuiltinSliderSet
#define btrcShimSliderSetAccentColor btrcShimBuiltinSliderSetAccentColor
#define btrcShimSliderSetTrackColor btrcShimBuiltinSliderSetTrackColor
#define btrcShimSelectCreate btrcShimBuiltinSelectCreate
#define btrcShimSelectClear btrcShimBuiltinSelectClear
#define btrcShimSelectAppend btrcShimBuiltinSelectAppend
#define btrcShimSelectShow btrcShimBuiltinSelectShow
#define btrcShimSelectDismiss btrcShimBuiltinSelectDismiss
#define btrcShimSelectNaturalWidth btrcShimBuiltinSelectNaturalWidth
#define btrcShimTextCreate btrcShimBuiltinTextCreate
#define btrcShimTextSet btrcShimBuiltinTextSet
#define btrcShimTextSetPlaceholder btrcShimBuiltinTextSetPlaceholder
#define btrcShimTextSetAlignment btrcShimBuiltinTextSetAlignment
#define btrcShimTextSetBorderless btrcShimBuiltinTextSetBorderless
#define btrcShimPictureCreate btrcShimBuiltinPictureCreate
#define btrcShimPictureSet btrcShimBuiltinPictureSet
#define btrcShimFillCreate btrcShimBuiltinFillCreate
#define btrcShimFillSet btrcShimBuiltinFillSet
#define btrcShimFillSetBorder btrcShimBuiltinFillSetBorder
#define btrcShimScrollbarCreate btrcShimBuiltinScrollbarCreate
#define btrcShimScrollbarSet btrcShimBuiltinScrollbarSet
#define btrcShimWindowSurfaceSource btrcShimBuiltinWindowSurfaceSource
#define btrcShimCanvasCreate btrcShimBuiltinCanvasCreate
#define btrcShimCanvasBegin btrcShimBuiltinCanvasBegin
#define btrcShimCanvasNumber btrcShimBuiltinCanvasNumber
#define btrcShimCanvasImage btrcShimBuiltinCanvasImage
#define btrcShimCanvasEnd btrcShimBuiltinCanvasEnd
#define btrcShimMaterialLimitation btrcShimBuiltinMaterialLimitation
#define btrcShimMaterialCreate btrcShimBuiltinMaterialCreate
#define btrcShimMaterialIsGlass btrcShimBuiltinMaterialIsGlass
#define btrcShimMaterialSetTint btrcShimBuiltinMaterialSetTint
#define btrcShimMaterialSetCornerRadius btrcShimBuiltinMaterialSetCornerRadius
#define btrcShimFrameTransport btrcShimBuiltinFrameTransport
#define btrcShimFrameCreate btrcShimBuiltinFrameCreate
#define btrcShimFrameListen btrcShimBuiltinFrameListen
#define btrcShimFrameDisconnect btrcShimBuiltinFrameDisconnect
#define btrcShimFramePresent btrcShimBuiltinFramePresent
#define btrcShimFrameAnnounce btrcShimBuiltinFrameAnnounce
#define btrcShimFrameTakeAnnouncement btrcShimBuiltinFrameTakeAnnouncement
#define btrcShimFrameWidth btrcShimBuiltinFrameWidth
#define btrcShimFrameHeight btrcShimBuiltinFrameHeight
#define btrcShimAccessibilityBegin btrcShimBuiltinAccessibilityBegin
#define btrcShimAccessibilityAdd btrcShimBuiltinAccessibilityAdd
#define btrcShimAccessibilityCommit btrcShimBuiltinAccessibilityCommit
#define btrcShimAccessibilityAnnounce btrcShimBuiltinAccessibilityAnnounce
#define btrcShimAccessibilityRemove btrcShimBuiltinAccessibilityRemove
#define btrcShimAccessibilityPlatformName btrcShimBuiltinAccessibilityPlatformName
#define btrcShimAccessibilityExposedCount btrcShimBuiltinAccessibilityExposedCount
#define btrcShimAccessibilityRead btrcShimBuiltinAccessibilityRead
#define btrcShimAccessibilityReadRole btrcShimBuiltinAccessibilityReadRole
#define btrcShimAccessibilityReadSubrole btrcShimBuiltinAccessibilityReadSubrole
#define btrcShimAccessibilityReadLabel btrcShimBuiltinAccessibilityReadLabel
#define btrcShimAccessibilityReadValue btrcShimBuiltinAccessibilityReadValue
#define btrcShimAccessibilityReadDepth btrcShimBuiltinAccessibilityReadDepth
#define btrcShimAccessibilityReadEnabled btrcShimBuiltinAccessibilityReadEnabled
#define btrcShimAccessibilityReadFocused btrcShimBuiltinAccessibilityReadFocused
#define btrcShimAccessibilityReadX btrcShimBuiltinAccessibilityReadX
#define btrcShimAccessibilityReadY btrcShimBuiltinAccessibilityReadY
#define btrcShimAccessibilityReadWidth btrcShimBuiltinAccessibilityReadWidth
#define btrcShimAccessibilityReadHeight btrcShimBuiltinAccessibilityReadHeight
#define btrcShimAccessibilityPerform btrcShimBuiltinAccessibilityPerform
#define btrcShimAccessibilityKeyAt btrcShimBuiltinAccessibilityKeyAt
#define btrcShimWindowDeliverText btrcShimBuiltinWindowDeliverText
#define btrcShimWindowDeliverComposition btrcShimBuiltinWindowDeliverComposition
#define btrcShimWindowDeliverCommand btrcShimBuiltinWindowDeliverCommand
#define btrcShimWindowDeliverKey btrcShimBuiltinWindowDeliverKey
#define btrcShimWindowTextInputCaret btrcShimBuiltinWindowTextInputCaret
#define btrcShimTextInputPlatformName btrcShimBuiltinTextInputPlatformName
#define btrcShimExternalCreate btrcShimBuiltinExternalCreate
#define btrcShimExternalState btrcShimBuiltinExternalState
#define btrcShimExternalMarkDirty btrcShimBuiltinExternalMarkDirty
#define btrcShimExternalPushText btrcShimBuiltinExternalPushText
#define btrcShimExternalRegisterPoller btrcShimBuiltinExternalRegisterPoller
#define btrcShimExternalAdoptWidget btrcShimBuiltinExternalAdoptWidget
#define btrcShimPortalExport btrcShimBuiltinPortalExport
#define btrcShimPortalIdentifier btrcShimBuiltinPortalIdentifier
#define btrcShimPortalRelease btrcShimBuiltinPortalRelease
#define btrcShimHostBeginPlacement btrcShimBuiltinHostBeginPlacement
#define btrcShimHostPlace btrcShimBuiltinHostPlace
#define btrcShimHostPlaceHole btrcShimBuiltinHostPlaceHole
#define btrcShimHostEndPlacement btrcShimBuiltinHostEndPlacement
#define btrcShimHostWidth btrcShimBuiltinHostWidth
#define btrcShimHostHeight btrcShimBuiltinHostHeight
#define btrcShimToolbarCreate btrcShimBuiltinToolbarCreate
#define btrcShimToolbarAddButton btrcShimBuiltinToolbarAddButton
#define btrcShimToolbarAddToggle btrcShimBuiltinToolbarAddToggle
#define btrcShimToolbarAddMenu btrcShimBuiltinToolbarAddMenu
#define btrcShimToolbarAddSearch btrcShimBuiltinToolbarAddSearch
#define btrcShimToolbarAddSpace btrcShimBuiltinToolbarAddSpace
#define btrcShimToolbarAddSeparator btrcShimBuiltinToolbarAddSeparator
#define btrcShimToolbarSetItemEnabled btrcShimBuiltinToolbarSetItemEnabled
#define btrcShimToolbarSetItemChecked btrcShimBuiltinToolbarSetItemChecked
#define btrcShimToolbarSetItemLabel btrcShimBuiltinToolbarSetItemLabel
#define btrcShimToolbarContentInset btrcShimBuiltinToolbarContentInset
#define btrcShimSplitCreate btrcShimBuiltinSplitCreate
#define btrcShimSplitPane btrcShimBuiltinSplitPane
#define btrcShimSplitSetWidths btrcShimBuiltinSplitSetWidths
#define btrcShimSplitSetCollapsed btrcShimBuiltinSplitSetCollapsed
#define btrcShimSplitCollapsed btrcShimBuiltinSplitCollapsed
#define btrcShimSplitWidth btrcShimBuiltinSplitWidth
#define btrcShimSplitAddItem btrcShimBuiltinSplitAddItem
#define btrcShimSplitSelectItem btrcShimBuiltinSplitSelectItem
#define btrcShimTableCreate btrcShimBuiltinTableCreate
#define btrcShimTableAddColumn btrcShimBuiltinTableAddColumn
#define btrcShimTableSetRowCount btrcShimBuiltinTableSetRowCount
#define btrcShimTableSetCell btrcShimBuiltinTableSetCell
#define btrcShimTableReloadRows btrcShimBuiltinTableReloadRows
#define btrcShimTableSetOutline btrcShimBuiltinTableSetOutline
#define btrcShimTableSetSelection btrcShimBuiltinTableSetSelection
#define btrcShimTableSelectedCount btrcShimBuiltinTableSelectedCount
#define btrcShimTableSelected btrcShimBuiltinTableSelected
#define btrcShimTableScrollToRow btrcShimBuiltinTableScrollToRow
#define btrcShimTableSetSort btrcShimBuiltinTableSetSort
#define btrcShimPopoverCreate btrcShimBuiltinPopoverCreate
#define btrcShimPopoverSetSize btrcShimBuiltinPopoverSetSize
#define btrcShimPopoverShow btrcShimBuiltinPopoverShow
#define btrcShimPopoverClose btrcShimBuiltinPopoverClose
#define btrcShimDialogCreate btrcShimBuiltinDialogCreate
#define btrcShimDialogSetButtons btrcShimBuiltinDialogSetButtons
#define btrcShimDialogContent btrcShimBuiltinDialogContent
#define btrcShimDialogShow btrcShimBuiltinDialogShow
#define btrcShimDialogClose btrcShimBuiltinDialogClose
#define btrcShimTabsCreate btrcShimBuiltinTabsCreate
#define btrcShimTabsInsert btrcShimBuiltinTabsInsert
#define btrcShimTabsRemove btrcShimBuiltinTabsRemove
#define btrcShimTabsSelect btrcShimBuiltinTabsSelect
#define btrcShimTabsSetLabel btrcShimBuiltinTabsSetLabel
#define btrcShimTabsSetAddButton btrcShimBuiltinTabsSetAddButton
#define btrcShimWindowSetBackdrop btrcShimBuiltinWindowSetBackdrop
#define btrcShimBackdropLimitation btrcShimBuiltinBackdropLimitation
#define btrcShimAccessibilityPublished btrcShimBuiltinAccessibilityPublished
#define btrcShimAccessibilitySpeak btrcShimBuiltinAccessibilitySpeak
#define btrcShimAccessibilityPushAction btrcShimBuiltinAccessibilityPushAction
#define btrcShimAccessibilityPlatformCount btrcShimBuiltinAccessibilityPlatformCount
#define btrcShimAccessibilityPlatformRead btrcShimBuiltinAccessibilityPlatformRead
#define btrcShimAccessibilityPlatformPerform btrcShimBuiltinAccessibilityPlatformPerform
#define btrcShimAccessibilityPlatformKeyAt btrcShimBuiltinAccessibilityPlatformKeyAt
#define btrcShimWebCreate btrcShimBuiltinWebCreate
#define btrcShimWebServeDirectory btrcShimBuiltinWebServeDirectory
#define btrcShimWebServeFiles btrcShimBuiltinWebServeFiles
#define btrcShimWebServeFile btrcShimBuiltinWebServeFile
#define btrcShimWebAllowOrigin btrcShimBuiltinWebAllowOrigin
#define btrcShimWebLoad btrcShimBuiltinWebLoad
#define btrcShimWebPost btrcShimBuiltinWebPost
#define btrcShimWindowShowColor btrcShimBuiltinWindowShowColor
#define btrcShimListCreate btrcShimBuiltinListCreate
#define btrcShimListStage btrcShimBuiltinListStage
#define btrcShimListReload btrcShimBuiltinListReload
#define btrcShimListReloadRows btrcShimBuiltinListReloadRows
#define btrcShimListInsert btrcShimBuiltinListInsert
#define btrcShimListRemove btrcShimBuiltinListRemove
#define btrcShimListMove btrcShimBuiltinListMove
#define btrcShimListScrollToRow btrcShimBuiltinListScrollToRow
#define btrcShimListFirstVisible btrcShimBuiltinListFirstVisible
#define btrcShimListEndVisible btrcShimBuiltinListEndVisible
#define btrcShimListBeginPlacement btrcShimBuiltinListBeginPlacement
#define btrcShimListPlace btrcShimBuiltinListPlace
#define btrcShimListEndPlacement btrcShimBuiltinListEndPlacement
#define btrcShimListAccessibleRowCount btrcShimBuiltinListAccessibleRowCount
#define btrcShimChildSurfaceCreate btrcShimBuiltinChildSurfaceCreate
#define btrcShimChildSurfaceSource btrcShimBuiltinChildSurfaceSource
#define btrcShimChildSurfacePlace btrcShimBuiltinChildSurfacePlace
#define btrcShimChildSurfaceDestroy btrcShimBuiltinChildSurfaceDestroy
#define btrcShimSwitchCreate btrcShimBuiltinSwitchCreate
#define btrcShimSwitchSet btrcShimBuiltinSwitchSet
#define btrcShimPictureSetSourceRect btrcShimBuiltinPictureSetSourceRect
#define btrcShimSegmentedCreate btrcShimBuiltinSegmentedCreate
#define btrcShimSegmentedClear btrcShimBuiltinSegmentedClear
#define btrcShimSegmentedAppend btrcShimBuiltinSegmentedAppend
#define btrcShimSegmentedSetSelected btrcShimBuiltinSegmentedSetSelected
#define btrcShimSegmentedSetSegmentIcon btrcShimBuiltinSegmentedSetSegmentIcon
#define btrcShimSegmentedSetSegmentEnabled btrcShimBuiltinSegmentedSetSegmentEnabled
#define btrcShimToolbarSetSearchText btrcShimBuiltinToolbarSetSearchText
#define btrcShimToolbarFocusSearch btrcShimBuiltinToolbarFocusSearch
#else
/* Generated by btrc */
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
#include <limits.h>

typedef struct BtrcGpuSurfaceSource BtrcGpuSurfaceSource;
typedef struct BtrcShimAccessible BtrcShimAccessible;
typedef struct BtrcShimAccessibleView BtrcShimAccessibleView;
typedef struct BtrcShimChildSurface BtrcShimChildSurface;
typedef struct BtrcShimControl BtrcShimControl;
typedef struct BtrcShimEvent BtrcShimEvent;
typedef struct BtrcShimExposed BtrcShimExposed;
typedef struct BtrcShimExternalMethods BtrcShimExternalMethods;
typedef struct BtrcShimFileDialog BtrcShimFileDialog;
typedef struct BtrcShimFolderDialog BtrcShimFolderDialog;
typedef struct BtrcShimMenu BtrcShimMenu;
typedef struct BtrcShimWindow BtrcShimWindow;
typedef struct BtrcShimWindowExport BtrcShimWindowExport;
typedef struct BtrcShimCoreFamily BtrcShimCoreFamily;
typedef struct BtrcShimControlsFamily BtrcShimControlsFamily;
typedef struct BtrcShimSurfaceFamily BtrcShimSurfaceFamily;
typedef struct BtrcShimCanvasFamily BtrcShimCanvasFamily;
typedef struct BtrcShimMaterialFamily BtrcShimMaterialFamily;
typedef struct BtrcShimSharedFrameFamily BtrcShimSharedFrameFamily;
typedef struct BtrcShimAccessibilityFamily BtrcShimAccessibilityFamily;
typedef struct BtrcShimExternalFamily BtrcShimExternalFamily;
typedef struct BtrcShimPortalFamily BtrcShimPortalFamily;
typedef struct BtrcShimHostFamily BtrcShimHostFamily;
typedef struct BtrcShimToolbarFamily BtrcShimToolbarFamily;
typedef struct BtrcShimSplitFamily BtrcShimSplitFamily;
typedef struct BtrcShimTableFamily BtrcShimTableFamily;
typedef struct BtrcShimPopoverFamily BtrcShimPopoverFamily;
typedef struct BtrcShimDialogFamily BtrcShimDialogFamily;
typedef struct BtrcShimTabsFamily BtrcShimTabsFamily;
typedef struct BtrcShimBackdropFamily BtrcShimBackdropFamily;
typedef struct BtrcShimAccessibilityHooksFamily BtrcShimAccessibilityHooksFamily;
typedef struct BtrcShimWebFamily BtrcShimWebFamily;
typedef struct BtrcShimColorFamily BtrcShimColorFamily;
typedef struct BtrcShimListFamily BtrcShimListFamily;
typedef struct BtrcShimChildSurfaceFamily BtrcShimChildSurfaceFamily;
typedef struct BtrcShimSwitchFamily BtrcShimSwitchFamily;
typedef struct BtrcShimPictureCropFamily BtrcShimPictureCropFamily;
typedef struct BtrcShimSegmentedFamily BtrcShimSegmentedFamily;
typedef struct BtrcShimToolbarSearchFamily BtrcShimToolbarSearchFamily;
typedef struct BtrcShimToolbarFocusFamily BtrcShimToolbarFocusFamily;
typedef struct BtrcShimHostServices BtrcShimHostServices;
typedef struct BtrcShimToolkit BtrcShimToolkit;
typedef struct BtrcShimModule BtrcShimModule;

typedef void (*BtrcShimControlsFamily_windowPlaceHole_fn)(BtrcShimWindow*, double, double, double, double, double, double, double, double);

typedef void (*BtrcShimHostFamily_hostPlaceHole_fn)(BtrcShimControl*, double, double, double, double, double, double, double, double);

typedef void (*BtrcShimControlsFamily_windowPlace_fn)(BtrcShimWindow*, BtrcShimControl*, double, double, double, double, double, double, double, double);

typedef void (*BtrcShimHostFamily_hostPlace_fn)(BtrcShimControl*, BtrcShimControl*, double, double, double, double, double, double, double, double);

typedef void (*BtrcShimAccessibilityFamily_accessibilityAdd_fn)(BtrcShimWindow*, unsigned int, long long, long long, int, const char*, const char*, const char*, float, float, float, float, unsigned int, double, double, double);

typedef const char* (*BtrcShimCoreFamily_error_fn)(void);

typedef unsigned int (*BtrcShimCoreFamily_modState_fn)(void);

typedef unsigned long (*BtrcShimCoreFamily_automationSerial_fn)(void);

typedef unsigned long long (*BtrcShimCoreFamily_ticksNS_fn)(void);

typedef int (*BtrcShimExternalFamily_externalRegisterPoller_arg0_fn)(void*);

typedef int (*BtrcShimCoreFamily_automationTextFocused_fn)(unsigned int);

typedef int (*BtrcShimCoreFamily_pollEvent_fn)(BtrcShimEvent*);

typedef int (*BtrcShimCoreFamily_windowWidth_fn)(BtrcShimWindow*);

typedef int (*BtrcShimControlsFamily_controlNaturalWidth_fn)(BtrcShimControl*);

typedef int (*BtrcShimCoreFamily_fileDialogState_fn)(BtrcShimFileDialog*);

typedef int (*BtrcShimCoreFamily_fileDialogPathCount_fn)(const BtrcShimFileDialog*);

typedef int (*BtrcShimCoreFamily_folderDialogState_fn)(BtrcShimFolderDialog*);

typedef bool (*BtrcShimCoreFamily_setClipboardText_fn)(const char*);

typedef bool (*BtrcShimCoreFamily_windowShow_fn)(BtrcShimWindow*);

typedef bool (*BtrcShimCanvasFamily_canvasEnd_fn)(BtrcShimControl*);

typedef const char* (*BtrcShimCoreFamily_folderDialogPath_fn)(const BtrcShimFolderDialog*);

typedef const char* (*BtrcShimPortalFamily_portalIdentifier_fn)(BtrcShimWindowExport*);

typedef void (*BtrcShimCoreFamily_free_fn)(char*);

typedef void (*BtrcShimCoreFamily_menuDismiss_fn)(BtrcShimMenu*);

typedef void (*BtrcShimCoreFamily_freePixels_fn)(unsigned char*);

typedef void (*BtrcShimCoreFamily_windowDestroy_fn)(BtrcShimWindow*);

typedef void (*BtrcShimControlsFamily_controlDestroy_fn)(BtrcShimControl*);

typedef void (*BtrcShimCoreFamily_fileDialogRelease_fn)(BtrcShimFileDialog*);

typedef void (*BtrcShimChildSurfaceFamily_childSurfaceDestroy_fn)(BtrcShimChildSurface*);

typedef void (*BtrcShimCoreFamily_folderDialogRelease_fn)(BtrcShimFolderDialog*);

typedef void (*BtrcShimToolkit_connect_fn)(const BtrcShimHostServices*);

typedef void (*BtrcShimPortalFamily_portalRelease_fn)(BtrcShimWindowExport*);

typedef void* (*BtrcShimExternalFamily_externalState_fn)(BtrcShimControl*);

typedef double (*BtrcShimCoreFamily_windowPixelDensity_fn)(BtrcShimWindow*);

typedef double (*BtrcShimHostFamily_hostWidth_fn)(BtrcShimControl*);

typedef long long (*BtrcShimCoreFamily_windowDisplayId_fn)(BtrcShimWindow*);

typedef unsigned int (*BtrcShimCoreFamily_windowNamed_fn)(const char*);

typedef unsigned int (*BtrcShimCoreFamily_windowId_fn)(BtrcShimWindow*);

typedef BtrcShimControl* (*BtrcShimControlsFamily_spinnerCreate_fn)(unsigned int);

typedef BtrcShimControl* (*BtrcShimDialogFamily_dialogContent_fn)(BtrcShimControl*);

typedef const BtrcShimToolkit* (*BtrcShimModule_entry_fn)(unsigned int);

typedef BtrcShimChildSurface* (*BtrcShimChildSurfaceFamily_childSurfaceCreate_fn)(BtrcShimWindow*);

typedef BtrcShimWindowExport* (*BtrcShimPortalFamily_portalExport_fn)(BtrcShimWindow*);

typedef BtrcShimAccessibleView* (*BtrcShimHostServices_accessibleViews_fn)(BtrcShimWindow*);

typedef int (*BtrcShimHostServices_textBytes_fn)(const char*, int);

typedef int (*BtrcShimCoreFamily_waitEvent_fn)(BtrcShimEvent*, int);

typedef int (*BtrcShimCoreFamily_automationAwait_fn)(unsigned long, int);

typedef int (*BtrcShimAccessibilityFamily_accessibilityExposedCount_fn)(BtrcShimWindow*, unsigned int);

typedef int (*BtrcShimAccessibilityHooksFamily_accessibilityPlatformCount_fn)(BtrcShimWindow*, BtrcShimAccessibleView*);

typedef int (*BtrcShimControlsFamily_controlNaturalHeightFor_fn)(BtrcShimControl*, int);

typedef bool (*BtrcShimToolkit_probe_fn)(char*, unsigned int);

typedef bool (*BtrcShimCoreFamily_windowSupportsMode_fn)(BtrcShimWindow*, int);

typedef bool (*BtrcShimAccessibilityFamily_windowDeliverText_fn)(BtrcShimWindow*, const char*);

typedef bool (*BtrcShimAccessibilityFamily_accessibilityCommit_fn)(BtrcShimWindow*, unsigned int);

typedef bool (*BtrcShimCoreFamily_windowPresentSheet_fn)(BtrcShimWindow*, BtrcShimWindow*);

typedef bool (*BtrcShimSurfaceFamily_windowSurfaceSource_fn)(BtrcShimWindow*, BtrcGpuSurfaceSource*);

typedef bool (*BtrcShimSplitFamily_splitCollapsed_fn)(BtrcShimControl*, int);

typedef bool (*BtrcShimExternalFamily_externalAdoptWidget_fn)(BtrcShimControl*, void*);

typedef bool (*BtrcShimHostServices_accessibleTakes_fn)(const BtrcShimAccessible*, int);

typedef bool (*BtrcShimChildSurfaceFamily_childSurfaceSource_fn)(BtrcShimChildSurface*, BtrcGpuSurfaceSource*);

typedef const char* (*BtrcShimSharedFrameFamily_frameListen_fn)(BtrcShimControl*, int);

typedef const char* (*BtrcShimCoreFamily_fileDialogPathAt_fn)(const BtrcShimFileDialog*, int);

typedef void (*BtrcShimCoreFamily_windowSetCursor_fn)(BtrcShimWindow*, int);

typedef void (*BtrcShimCoreFamily_windowSetDarkAppearance_fn)(BtrcShimWindow*, bool);

typedef void (*BtrcShimCoreFamily_windowSetTitle_fn)(BtrcShimWindow*, const char*);

typedef void (*BtrcShimAccessibilityFamily_accessibilityRemove_fn)(BtrcShimWindow*, unsigned int);

typedef void (*BtrcShimControlsFamily_buttonSetRole_fn)(BtrcShimControl*, int);

typedef void (*BtrcShimControlsFamily_controlSetEnabled_fn)(BtrcShimControl*, bool);

typedef void (*BtrcShimControlsFamily_controlSetToolTip_fn)(BtrcShimControl*, const char*);

typedef void (*BtrcShimControlsFamily_buttonBeginSymbol_fn)(BtrcShimControl*, double);

typedef void (*BtrcShimExternalFamily_externalRegisterPoller_fn)(BtrcShimExternalFamily_externalRegisterPoller_arg0_fn, void*);

typedef double (*BtrcShimAccessibilityFamily_windowTextInputCaret_fn)(BtrcShimWindow*, int);

typedef double (*BtrcShimSplitFamily_splitWidth_fn)(BtrcShimControl*, int);

typedef BtrcShimControl* (*BtrcShimMaterialFamily_materialCreate_fn)(unsigned int, int);

typedef BtrcShimControl* (*BtrcShimControlsFamily_scrollbarCreate_fn)(unsigned int, bool);

typedef BtrcShimControl* (*BtrcShimControlsFamily_buttonCreate_fn)(unsigned int, const char*);

typedef BtrcShimControl* (*BtrcShimToolbarFamily_toolbarCreate_fn)(BtrcShimWindow*, unsigned int);

typedef BtrcShimControl* (*BtrcShimSplitFamily_splitPane_fn)(BtrcShimControl*, int);

typedef BtrcShimAccessible* (*BtrcShimHostServices_accessibleNode_fn)(BtrcShimAccessibleView*, long long);

typedef BtrcShimAccessibleView* (*BtrcShimHostServices_accessibleViewOf_fn)(BtrcShimWindow*, unsigned int);

typedef int (*BtrcShimCoreFamily_automationPointer_fn)(unsigned int, double*, double*);

typedef bool (*BtrcShimAccessibilityFamily_windowDeliverKey_fn)(BtrcShimWindow*, const char*, int);

typedef bool (*BtrcShimAccessibilityFamily_accessibilityRead_fn)(BtrcShimWindow*, unsigned int, int);

typedef void (*BtrcShimCoreFamily_setLiveResizeCallback_arg0_fn)(unsigned int, int, int);

typedef void (*BtrcShimCoreFamily_windowSetSize_fn)(BtrcShimWindow*, int, int);

typedef void (*BtrcShimCoreFamily_windowRequestMode_fn)(BtrcShimWindow*, int, bool);

typedef void (*BtrcShimAccessibilityFamily_accessibilityAnnounce_fn)(BtrcShimWindow*, const char*, bool);

typedef void (*BtrcShimCoreFamily_windowShowMessage_fn)(BtrcShimWindow*, const char*, const char*);

typedef void (*BtrcShimAccessibilityHooksFamily_accessibilityPublished_fn)(BtrcShimWindow*, BtrcShimAccessibleView*, bool);

typedef void (*BtrcShimTableFamily_tableReloadRows_fn)(BtrcShimControl*, int, int);

typedef void (*BtrcShimToolbarFamily_toolbarSetItemEnabled_fn)(BtrcShimControl*, int, bool);

typedef void (*BtrcShimToolbarFamily_toolbarAddSearch_fn)(BtrcShimControl*, int, const char*);

typedef void (*BtrcShimListFamily_listStage_fn)(BtrcShimControl*, int, double);

typedef void (*BtrcShimSharedFrameFamily_frameAnnounce_fn)(BtrcShimControl*, bool, unsigned int);

typedef void (*BtrcShimControlsFamily_selectAppend_fn)(BtrcShimControl*, const char*, bool);

typedef void (*BtrcShimControlsFamily_controlSetFont_fn)(BtrcShimControl*, double, bool);

typedef void (*BtrcShimPopoverFamily_popoverSetSize_fn)(BtrcShimControl*, double, double);

typedef unsigned char* (*BtrcShimCoreFamily_captureWindowRgba_fn)(unsigned int, int*, int*);

typedef BtrcShimWindow* (*BtrcShimCoreFamily_windowCreate_fn)(const char*, int, int);

typedef BtrcShimControl* (*BtrcShimControlsFamily_textCreate_fn)(unsigned int, const char*, const char*);

typedef BtrcShimControl* (*BtrcShimExternalFamily_externalCreate_fn)(unsigned int, void*, const BtrcShimExternalMethods*);

typedef BtrcShimControl* (*BtrcShimControlsFamily_levelCreate_fn)(unsigned int, double, double);

typedef BtrcShimControl* (*BtrcShimSplitFamily_splitCreate_fn)(BtrcShimWindow*, unsigned int, int);

typedef BtrcShimControl* (*BtrcShimDialogFamily_dialogCreate_fn)(BtrcShimWindow*, unsigned int, const char*);

typedef BtrcShimAccessible* (*BtrcShimHostServices_accessibleHit_fn)(BtrcShimAccessibleView*, double, double);

typedef BtrcShimFolderDialog* (*BtrcShimCoreFamily_folderDialogOpen_fn)(BtrcShimWindow*, const char*, const char*);

typedef bool (*BtrcShimCoreFamily_menuPresent_fn)(BtrcShimMenu*, BtrcShimWindow*, double, double);

typedef bool (*BtrcShimCoreFamily_injectKey_fn)(unsigned int, const char*, const char*, unsigned int);

typedef bool (*BtrcShimAccessibilityFamily_windowDeliverComposition_fn)(BtrcShimWindow*, const char*, int, int);

typedef bool (*BtrcShimAccessibilityFamily_accessibilityPerform_fn)(BtrcShimWindow*, unsigned int, int, int);

typedef bool (*BtrcShimAccessibilityHooksFamily_accessibilityPushAction_fn)(BtrcShimWindow*, unsigned int, long long, int);

typedef bool (*BtrcShimControlsFamily_windowDrawControls_fn)(BtrcShimWindow*, unsigned char*, int, int);

typedef bool (*BtrcShimAccessibilityHooksFamily_accessibilityPlatformPerform_fn)(BtrcShimWindow*, BtrcShimAccessibleView*, int, int);

typedef bool (*BtrcShimAccessibilityHooksFamily_accessibilityPlatformRead_fn)(BtrcShimWindow*, BtrcShimAccessibleView*, int, BtrcShimExposed*);

typedef void (*BtrcShimCoreFamily_windowShowPicture_fn)(BtrcShimWindow*, const unsigned char*, int, int);

typedef void (*BtrcShimTableFamily_tableSetSelection_fn)(BtrcShimControl*, int, int, bool);

typedef void (*BtrcShimControlsFamily_selectShow_fn)(BtrcShimControl*, int, const char*, bool);

typedef void (*BtrcShimSegmentedFamily_segmentedAppend_fn)(BtrcShimControl*, const char*, const char*, bool);

typedef void (*BtrcShimWebFamily_webServeFile_fn)(BtrcShimControl*, const char*, const unsigned char*, unsigned long long);

typedef void (*BtrcShimControlsFamily_scrollbarSet_fn)(BtrcShimControl*, double, double, double);

typedef void (*BtrcShimExternalFamily_externalPushText_fn)(BtrcShimControl*, unsigned int, int, const char*);

typedef void (*BtrcShimControlsFamily_pictureSet_fn)(BtrcShimControl*, const unsigned char*, int, int);

typedef long long (*BtrcShimAccessibilityFamily_accessibilityKeyAt_fn)(BtrcShimWindow*, unsigned int, double, double);

typedef long long (*BtrcShimAccessibilityHooksFamily_accessibilityPlatformKeyAt_fn)(BtrcShimWindow*, BtrcShimAccessibleView*, double, double);

typedef int (*BtrcShimCoreFamily_windowConfirm_fn)(BtrcShimWindow*, const char*, const char*, const char*, int);

typedef bool (*BtrcShimCoreFamily_injectClick_fn)(unsigned int, double, double, int, int);

typedef bool (*BtrcShimCoreFamily_injectPinch_fn)(unsigned int, double, double, double, int);

typedef bool (*BtrcShimMaterialFamily_materialSetTint_fn)(BtrcShimControl*, double, double, double, double);

typedef void (*BtrcShimCoreFamily_windowSetTextInputArea_fn)(BtrcShimWindow*, int, int, int, int);

typedef void (*BtrcShimCoreFamily_windowSafeAreaInsets_fn)(BtrcShimWindow*, double*, double*, double*, double*);

typedef void (*BtrcShimTableFamily_tableSetOutline_fn)(BtrcShimControl*, int, int, bool, bool);

typedef void (*BtrcShimSplitFamily_splitAddItem_fn)(BtrcShimControl*, int, int, const char*, const char*);

typedef void (*BtrcShimToolbarFamily_toolbarAddToggle_fn)(BtrcShimControl*, int, const char*, const char*, bool);

typedef void (*BtrcShimToolbarFamily_toolbarAddButton_fn)(BtrcShimControl*, int, const char*, const char*, const char*);

typedef void (*BtrcShimToolbarFamily_toolbarAddMenu_fn)(BtrcShimControl*, int, const char*, const char*, BtrcShimMenu*);

typedef void (*BtrcShimTableFamily_tableAddColumn_fn)(BtrcShimControl*, int, const char*, double, unsigned int);

typedef void (*BtrcShimSplitFamily_splitSetWidths_fn)(BtrcShimControl*, int, double, double, double);

typedef void (*BtrcShimDialogFamily_dialogSetButtons_fn)(BtrcShimControl*, const char*, const char*, const char*, int);

typedef void (*BtrcShimControlsFamily_buttonSymbolCircle_fn)(BtrcShimControl*, double, double, double, double);

typedef bool (*BtrcShimCoreFamily_injectDrag_fn)(unsigned int, double, double, double, double, int);

typedef bool (*BtrcShimCoreFamily_injectScroll_fn)(unsigned int, double, double, double, double, bool);

typedef void (*BtrcShimAccessibilityFamily_accessibilityBegin_fn)(BtrcShimWindow*, unsigned int, float, float, float, float);

typedef void (*BtrcShimControlsFamily_fillSet_fn)(BtrcShimControl*, int, int, int, int, double);

typedef void (*BtrcShimTableFamily_tableSetCell_fn)(BtrcShimControl*, int, int, const char*, const char*, bool);

typedef void (*BtrcShimControlsFamily_labelSetColor_fn)(BtrcShimControl*, bool, int, int, int, int);

typedef void (*BtrcShimPictureCropFamily_pictureSetSourceRect_fn)(BtrcShimControl*, bool, double, double, double, double);

typedef void (*BtrcShimControlsFamily_buttonSymbolLine_fn)(BtrcShimControl*, double, double, double, double, double);

typedef void (*BtrcShimChildSurfaceFamily_childSurfacePlace_fn)(BtrcShimChildSurface*, double, double, double, double, bool);

typedef unsigned char* (*BtrcShimCoreFamily_rasterizeText_fn)(const char*, double, bool, int, int*, int*);

typedef BtrcShimControl* (*BtrcShimTabsFamily_tabsInsert_fn)(BtrcShimControl*, int, int, const char*, const char*, bool);

typedef bool (*BtrcShimColorFamily_windowShowColor_fn)(BtrcShimWindow*, int, int, int, int, int, int);

typedef bool (*BtrcShimCoreFamily_windowSetPixelCursor_fn)(BtrcShimWindow*, const unsigned char*, int, int, int, int, double);

typedef char* (*BtrcShimCoreFamily_windowPrompt_fn)(BtrcShimWindow*, const char*, const char*, const char*, const char*, const char*, const char*);

typedef void (*BtrcShimListFamily_listPlace_fn)(BtrcShimControl*, int, BtrcShimControl*, double, double, double, double);

typedef void (*BtrcShimControlsFamily_buttonSymbolTriangle_fn)(BtrcShimControl*, double, double, double, double, double, double);

typedef BtrcShimFileDialog* (*BtrcShimCoreFamily_fileDialogOpen_fn)(BtrcShimWindow*, int, const char*, const char*, const char*, const char*, bool);

typedef bool (*BtrcShimPopoverFamily_popoverShow_fn)(BtrcShimControl*, BtrcShimControl*, BtrcShimWindow*, double, double, double, double, int);

typedef bool (*BtrcShimCoreFamily_init_fn)(void);

typedef char* (*BtrcShimCoreFamily_getClipboardText_fn)(void);

typedef double (*BtrcShimAccessibilityFamily_accessibilityReadX_fn)(void);

typedef int (*BtrcShimCoreFamily_inputModality_fn)(void);

typedef void (*BtrcShimCoreFamily_setDarkAppearance_fn)(bool);

struct BtrcShimControlsFamily {
    unsigned int size;
    BtrcShimControlsFamily_controlDestroy_fn controlDestroy;
    BtrcShimControlsFamily_controlSetEnabled_fn controlSetEnabled;
    BtrcShimControlsFamily_controlSetToolTip_fn controlSetToolTip;
    BtrcShimControlsFamily_controlSetToolTip_fn controlSetAccessibilityLabel;
    BtrcShimControlsFamily_controlDestroy_fn controlFocus;
    BtrcShimControlsFamily_controlSetFont_fn controlSetFont;
    BtrcShimControlsFamily_controlNaturalWidth_fn controlNaturalWidth;
    BtrcShimControlsFamily_controlNaturalWidth_fn controlNaturalHeight;
    BtrcShimControlsFamily_controlNaturalHeightFor_fn controlNaturalHeightFor;
    BtrcShimCoreFamily_windowDestroy_fn windowBeginPlacement;
    BtrcShimControlsFamily_windowPlace_fn windowPlace;
    BtrcShimControlsFamily_windowPlaceHole_fn windowPlaceHole;
    BtrcShimCoreFamily_windowDestroy_fn windowEndPlacement;
    BtrcShimControlsFamily_windowDrawControls_fn windowDrawControls;
    BtrcShimControlsFamily_buttonCreate_fn buttonCreate;
    BtrcShimControlsFamily_controlSetToolTip_fn buttonSetTitle;
    BtrcShimControlsFamily_controlSetEnabled_fn buttonSetCentered;
    BtrcShimControlsFamily_buttonBeginSymbol_fn buttonBeginSymbol;
    BtrcShimControlsFamily_buttonSymbolLine_fn buttonSymbolLine;
    BtrcShimControlsFamily_buttonSymbolTriangle_fn buttonSymbolTriangle;
    BtrcShimControlsFamily_buttonSymbolTriangle_fn buttonSymbolRectangle;
    BtrcShimControlsFamily_buttonSymbolCircle_fn buttonSymbolCircle;
    BtrcShimControlsFamily_controlSetEnabled_fn buttonSetBordered;
    BtrcShimControlsFamily_controlSetEnabled_fn buttonSetSelected;
    BtrcShimControlsFamily_controlSetEnabled_fn buttonSetTransparent;
    BtrcShimControlsFamily_buttonSetRole_fn buttonSetRole;
    BtrcShimControlsFamily_buttonCreate_fn labelCreate;
    BtrcShimControlsFamily_controlSetToolTip_fn labelSetText;
    BtrcShimControlsFamily_controlSetEnabled_fn labelSetSecondary;
    BtrcShimControlsFamily_controlSetEnabled_fn labelSetCentered;
    BtrcShimControlsFamily_controlSetEnabled_fn labelSetWrapping;
    BtrcShimControlsFamily_controlSetEnabled_fn labelSetMonospacedDigits;
    BtrcShimControlsFamily_labelSetColor_fn labelSetColor;
    BtrcShimControlsFamily_buttonSetRole_fn labelSetAlignment;
    BtrcShimControlsFamily_spinnerCreate_fn spinnerCreate;
    BtrcShimControlsFamily_controlSetEnabled_fn spinnerSetRunning;
    BtrcShimControlsFamily_labelSetColor_fn spinnerSetColor;
    BtrcShimControlsFamily_levelCreate_fn levelCreate;
    BtrcShimControlsFamily_buttonBeginSymbol_fn levelSetValue;
    BtrcShimControlsFamily_spinnerCreate_fn sliderCreate;
    BtrcShimControlsFamily_buttonSymbolCircle_fn sliderSet;
    BtrcShimControlsFamily_labelSetColor_fn sliderSetAccentColor;
    BtrcShimControlsFamily_labelSetColor_fn sliderSetTrackColor;
    BtrcShimControlsFamily_spinnerCreate_fn selectCreate;
    BtrcShimControlsFamily_controlDestroy_fn selectClear;
    BtrcShimControlsFamily_selectAppend_fn selectAppend;
    BtrcShimControlsFamily_selectShow_fn selectShow;
    BtrcShimControlsFamily_controlDestroy_fn selectDismiss;
    BtrcShimControlsFamily_controlNaturalWidth_fn selectNaturalWidth;
    BtrcShimControlsFamily_textCreate_fn textCreate;
    BtrcShimControlsFamily_controlSetToolTip_fn textSet;
    BtrcShimControlsFamily_controlSetToolTip_fn textSetPlaceholder;
    BtrcShimControlsFamily_buttonSetRole_fn textSetAlignment;
    BtrcShimControlsFamily_controlSetEnabled_fn textSetBorderless;
    BtrcShimControlsFamily_spinnerCreate_fn pictureCreate;
    BtrcShimControlsFamily_pictureSet_fn pictureSet;
    BtrcShimControlsFamily_spinnerCreate_fn fillCreate;
    BtrcShimControlsFamily_fillSet_fn fillSet;
    BtrcShimControlsFamily_fillSet_fn fillSetBorder;
    BtrcShimControlsFamily_scrollbarCreate_fn scrollbarCreate;
    BtrcShimControlsFamily_scrollbarSet_fn scrollbarSet;
};

struct BtrcShimSurfaceFamily {
    unsigned int size;
    BtrcShimSurfaceFamily_windowSurfaceSource_fn windowSurfaceSource;
};

struct BtrcShimCanvasFamily {
    unsigned int size;
    BtrcShimControlsFamily_spinnerCreate_fn canvasCreate;
    BtrcShimControlsFamily_controlDestroy_fn canvasBegin;
    BtrcShimControlsFamily_buttonBeginSymbol_fn canvasNumber;
    BtrcShimControlsFamily_pictureSet_fn canvasImage;
    BtrcShimCanvasFamily_canvasEnd_fn canvasEnd;
};

struct BtrcShimMaterialFamily {
    unsigned int size;
    BtrcShimCoreFamily_error_fn materialLimitation;
    BtrcShimMaterialFamily_materialCreate_fn materialCreate;
    BtrcShimCanvasFamily_canvasEnd_fn materialIsGlass;
    BtrcShimMaterialFamily_materialSetTint_fn materialSetTint;
    BtrcShimControlsFamily_buttonBeginSymbol_fn materialSetCornerRadius;
};

struct BtrcShimSharedFrameFamily {
    unsigned int size;
    BtrcShimCoreFamily_error_fn frameTransport;
    BtrcShimControlsFamily_spinnerCreate_fn frameCreate;
    BtrcShimSharedFrameFamily_frameListen_fn frameListen;
    BtrcShimControlsFamily_controlDestroy_fn frameDisconnect;
    BtrcShimCanvasFamily_canvasEnd_fn framePresent;
    BtrcShimSharedFrameFamily_frameAnnounce_fn frameAnnounce;
    BtrcShimCanvasFamily_canvasEnd_fn frameTakeAnnouncement;
    BtrcShimControlsFamily_controlNaturalWidth_fn frameWidth;
    BtrcShimControlsFamily_controlNaturalWidth_fn frameHeight;
};

struct BtrcShimAccessibilityFamily {
    unsigned int size;
    BtrcShimAccessibilityFamily_accessibilityBegin_fn accessibilityBegin;
    BtrcShimAccessibilityFamily_accessibilityAdd_fn accessibilityAdd;
    BtrcShimAccessibilityFamily_accessibilityCommit_fn accessibilityCommit;
    BtrcShimAccessibilityFamily_accessibilityAnnounce_fn accessibilityAnnounce;
    BtrcShimAccessibilityFamily_accessibilityRemove_fn accessibilityRemove;
    BtrcShimCoreFamily_error_fn accessibilityPlatformName;
    BtrcShimAccessibilityFamily_accessibilityExposedCount_fn accessibilityExposedCount;
    BtrcShimAccessibilityFamily_accessibilityRead_fn accessibilityRead;
    BtrcShimCoreFamily_error_fn accessibilityReadRole;
    BtrcShimCoreFamily_error_fn accessibilityReadSubrole;
    BtrcShimCoreFamily_error_fn accessibilityReadLabel;
    BtrcShimCoreFamily_error_fn accessibilityReadValue;
    BtrcShimCoreFamily_inputModality_fn accessibilityReadDepth;
    BtrcShimCoreFamily_init_fn accessibilityReadEnabled;
    BtrcShimCoreFamily_init_fn accessibilityReadFocused;
    BtrcShimAccessibilityFamily_accessibilityReadX_fn accessibilityReadX;
    BtrcShimAccessibilityFamily_accessibilityReadX_fn accessibilityReadY;
    BtrcShimAccessibilityFamily_accessibilityReadX_fn accessibilityReadWidth;
    BtrcShimAccessibilityFamily_accessibilityReadX_fn accessibilityReadHeight;
    BtrcShimAccessibilityFamily_accessibilityPerform_fn accessibilityPerform;
    BtrcShimAccessibilityFamily_accessibilityKeyAt_fn accessibilityKeyAt;
    BtrcShimAccessibilityFamily_windowDeliverText_fn windowDeliverText;
    BtrcShimAccessibilityFamily_windowDeliverComposition_fn windowDeliverComposition;
    BtrcShimAccessibilityFamily_windowDeliverText_fn windowDeliverCommand;
    BtrcShimAccessibilityFamily_windowDeliverKey_fn windowDeliverKey;
    BtrcShimAccessibilityFamily_windowTextInputCaret_fn windowTextInputCaret;
    BtrcShimCoreFamily_error_fn textInputPlatformName;
};

struct BtrcShimExternalFamily {
    unsigned int size;
    BtrcShimExternalFamily_externalCreate_fn externalCreate;
    BtrcShimExternalFamily_externalState_fn externalState;
    BtrcShimControlsFamily_controlDestroy_fn externalMarkDirty;
    BtrcShimExternalFamily_externalPushText_fn externalPushText;
    BtrcShimExternalFamily_externalRegisterPoller_fn externalRegisterPoller;
    BtrcShimExternalFamily_externalAdoptWidget_fn externalAdoptWidget;
};

struct BtrcShimPortalFamily {
    unsigned int size;
    BtrcShimPortalFamily_portalExport_fn portalExport;
    BtrcShimPortalFamily_portalIdentifier_fn portalIdentifier;
    BtrcShimPortalFamily_portalRelease_fn portalRelease;
};

struct BtrcShimHostFamily {
    unsigned int size;
    BtrcShimControlsFamily_controlDestroy_fn hostBeginPlacement;
    BtrcShimHostFamily_hostPlace_fn hostPlace;
    BtrcShimHostFamily_hostPlaceHole_fn hostPlaceHole;
    BtrcShimControlsFamily_controlDestroy_fn hostEndPlacement;
    BtrcShimHostFamily_hostWidth_fn hostWidth;
    BtrcShimHostFamily_hostWidth_fn hostHeight;
};

struct BtrcShimToolbarFamily {
    unsigned int size;
    BtrcShimToolbarFamily_toolbarCreate_fn toolbarCreate;
    BtrcShimToolbarFamily_toolbarAddButton_fn toolbarAddButton;
    BtrcShimToolbarFamily_toolbarAddToggle_fn toolbarAddToggle;
    BtrcShimToolbarFamily_toolbarAddMenu_fn toolbarAddMenu;
    BtrcShimToolbarFamily_toolbarAddSearch_fn toolbarAddSearch;
    BtrcShimControlsFamily_controlSetEnabled_fn toolbarAddSpace;
    BtrcShimControlsFamily_controlDestroy_fn toolbarAddSeparator;
    BtrcShimToolbarFamily_toolbarSetItemEnabled_fn toolbarSetItemEnabled;
    BtrcShimToolbarFamily_toolbarSetItemEnabled_fn toolbarSetItemChecked;
    BtrcShimToolbarFamily_toolbarAddSearch_fn toolbarSetItemLabel;
    BtrcShimHostFamily_hostWidth_fn toolbarContentInset;
};

struct BtrcShimSplitFamily {
    unsigned int size;
    BtrcShimSplitFamily_splitCreate_fn splitCreate;
    BtrcShimSplitFamily_splitPane_fn splitPane;
    BtrcShimSplitFamily_splitSetWidths_fn splitSetWidths;
    BtrcShimToolbarFamily_toolbarSetItemEnabled_fn splitSetCollapsed;
    BtrcShimSplitFamily_splitCollapsed_fn splitCollapsed;
    BtrcShimSplitFamily_splitWidth_fn splitWidth;
    BtrcShimSplitFamily_splitAddItem_fn splitAddItem;
    BtrcShimControlsFamily_buttonSetRole_fn splitSelectItem;
};

struct BtrcShimTableFamily {
    unsigned int size;
    BtrcShimControlsFamily_scrollbarCreate_fn tableCreate;
    BtrcShimTableFamily_tableAddColumn_fn tableAddColumn;
    BtrcShimControlsFamily_buttonSetRole_fn tableSetRowCount;
    BtrcShimTableFamily_tableSetCell_fn tableSetCell;
    BtrcShimTableFamily_tableReloadRows_fn tableReloadRows;
    BtrcShimTableFamily_tableSetOutline_fn tableSetOutline;
    BtrcShimTableFamily_tableSetSelection_fn tableSetSelection;
    BtrcShimControlsFamily_controlNaturalWidth_fn tableSelectedCount;
    BtrcShimControlsFamily_controlNaturalHeightFor_fn tableSelected;
    BtrcShimControlsFamily_buttonSetRole_fn tableScrollToRow;
    BtrcShimToolbarFamily_toolbarSetItemEnabled_fn tableSetSort;
};

struct BtrcShimPopoverFamily {
    unsigned int size;
    BtrcShimControlsFamily_spinnerCreate_fn popoverCreate;
    BtrcShimPopoverFamily_popoverSetSize_fn popoverSetSize;
    BtrcShimPopoverFamily_popoverShow_fn popoverShow;
    BtrcShimControlsFamily_controlDestroy_fn popoverClose;
};

struct BtrcShimDialogFamily {
    unsigned int size;
    BtrcShimDialogFamily_dialogCreate_fn dialogCreate;
    BtrcShimDialogFamily_dialogSetButtons_fn dialogSetButtons;
    BtrcShimDialogFamily_dialogContent_fn dialogContent;
    BtrcShimCanvasFamily_canvasEnd_fn dialogShow;
    BtrcShimControlsFamily_controlDestroy_fn dialogClose;
};

struct BtrcShimTabsFamily {
    unsigned int size;
    BtrcShimMaterialFamily_materialCreate_fn tabsCreate;
    BtrcShimTabsFamily_tabsInsert_fn tabsInsert;
    BtrcShimControlsFamily_buttonSetRole_fn tabsRemove;
    BtrcShimControlsFamily_buttonSetRole_fn tabsSelect;
    BtrcShimToolbarFamily_toolbarAddSearch_fn tabsSetLabel;
    BtrcShimControlsFamily_controlSetEnabled_fn tabsSetAddButton;
};

struct BtrcShimBackdropFamily {
    unsigned int size;
    BtrcShimCoreFamily_windowSupportsMode_fn windowSetBackdrop;
    BtrcShimCoreFamily_error_fn backdropLimitation;
};

struct BtrcShimAccessibilityHooksFamily {
    unsigned int size;
    BtrcShimAccessibilityHooksFamily_accessibilityPublished_fn accessibilityPublished;
    BtrcShimAccessibilityFamily_accessibilityAnnounce_fn accessibilitySpeak;
    BtrcShimAccessibilityHooksFamily_accessibilityPushAction_fn accessibilityPushAction;
    BtrcShimAccessibilityHooksFamily_accessibilityPlatformCount_fn accessibilityPlatformCount;
    BtrcShimAccessibilityHooksFamily_accessibilityPlatformRead_fn accessibilityPlatformRead;
    BtrcShimAccessibilityHooksFamily_accessibilityPlatformPerform_fn accessibilityPlatformPerform;
    BtrcShimAccessibilityHooksFamily_accessibilityPlatformKeyAt_fn accessibilityPlatformKeyAt;
};

struct BtrcShimWebFamily {
    unsigned int size;
    BtrcShimControlsFamily_spinnerCreate_fn webCreate;
    BtrcShimControlsFamily_controlSetToolTip_fn webServeDirectory;
    BtrcShimControlsFamily_controlDestroy_fn webServeFiles;
    BtrcShimWebFamily_webServeFile_fn webServeFile;
    BtrcShimControlsFamily_controlSetToolTip_fn webAllowOrigin;
    BtrcShimControlsFamily_controlSetToolTip_fn webLoad;
    BtrcShimControlsFamily_controlSetToolTip_fn webPost;
};

struct BtrcShimColorFamily {
    unsigned int size;
    BtrcShimColorFamily_windowShowColor_fn windowShowColor;
};

struct BtrcShimListFamily {
    unsigned int size;
    BtrcShimControlsFamily_spinnerCreate_fn listCreate;
    BtrcShimListFamily_listStage_fn listStage;
    BtrcShimControlsFamily_buttonSetRole_fn listReload;
    BtrcShimTableFamily_tableReloadRows_fn listReloadRows;
    BtrcShimTableFamily_tableReloadRows_fn listInsert;
    BtrcShimTableFamily_tableReloadRows_fn listRemove;
    BtrcShimTableFamily_tableReloadRows_fn listMove;
    BtrcShimTableFamily_tableReloadRows_fn listScrollToRow;
    BtrcShimControlsFamily_controlNaturalWidth_fn listFirstVisible;
    BtrcShimControlsFamily_controlNaturalWidth_fn listEndVisible;
    BtrcShimListFamily_listStage_fn listBeginPlacement;
    BtrcShimListFamily_listPlace_fn listPlace;
    BtrcShimControlsFamily_buttonSetRole_fn listEndPlacement;
    BtrcShimControlsFamily_controlNaturalWidth_fn listAccessibleRowCount;
};

struct BtrcShimChildSurfaceFamily {
    unsigned int size;
    BtrcShimChildSurfaceFamily_childSurfaceCreate_fn childSurfaceCreate;
    BtrcShimChildSurfaceFamily_childSurfaceSource_fn childSurfaceSource;
    BtrcShimChildSurfaceFamily_childSurfacePlace_fn childSurfacePlace;
    BtrcShimChildSurfaceFamily_childSurfaceDestroy_fn childSurfaceDestroy;
};

struct BtrcShimSwitchFamily {
    unsigned int size;
    BtrcShimControlsFamily_scrollbarCreate_fn switchCreate;
    BtrcShimControlsFamily_controlSetEnabled_fn switchSet;
};

struct BtrcShimPictureCropFamily {
    unsigned int size;
    BtrcShimPictureCropFamily_pictureSetSourceRect_fn pictureSetSourceRect;
};

struct BtrcShimSegmentedFamily {
    unsigned int size;
    BtrcShimControlsFamily_spinnerCreate_fn segmentedCreate;
    BtrcShimControlsFamily_controlDestroy_fn segmentedClear;
    BtrcShimSegmentedFamily_segmentedAppend_fn segmentedAppend;
    BtrcShimControlsFamily_buttonSetRole_fn segmentedSetSelected;
    BtrcShimToolbarFamily_toolbarAddSearch_fn segmentedSetSegmentIcon;
    BtrcShimToolbarFamily_toolbarSetItemEnabled_fn segmentedSetSegmentEnabled;
};

struct BtrcShimToolbarSearchFamily {
    unsigned int size;
    BtrcShimToolbarFamily_toolbarAddSearch_fn toolbarSetSearchText;
};

struct BtrcShimToolbarFocusFamily {
    unsigned int size;
    BtrcShimControlsFamily_buttonSetRole_fn toolbarFocusSearch;
};

struct BtrcShimHostServices {
    unsigned int size;
    const BtrcShimAccessibilityFamily* store;
    BtrcShimHostServices_accessibleViews_fn accessibleViews;
    BtrcShimHostServices_accessibleViewOf_fn accessibleViewOf;
    BtrcShimHostServices_accessibleNode_fn accessibleNode;
    BtrcShimHostServices_accessibleHit_fn accessibleHit;
    BtrcShimHostServices_accessibleTakes_fn accessibleTakes;
    BtrcShimCoreFamily_windowDestroy_fn accessibilityForget;
    BtrcShimHostServices_textBytes_fn textBytes;
    BtrcShimHostServices_textBytes_fn textCharacters;
};

struct BtrcShimToolkit {
    unsigned int size;
    unsigned int abiVersion;
    const char* name;
    BtrcShimToolkit_probe_fn probe;
    const BtrcShimCoreFamily* core;
    const BtrcShimControlsFamily* controls;
    const BtrcShimSurfaceFamily* surface;
    const BtrcShimCanvasFamily* canvas;
    const BtrcShimMaterialFamily* material;
    const BtrcShimSharedFrameFamily* sharedFrame;
    const BtrcShimAccessibilityFamily* accessibility;
    const BtrcShimExternalFamily* external;
    const BtrcShimPortalFamily* portal;
    const BtrcShimHostFamily* host;
    const BtrcShimToolbarFamily* toolbar;
    const BtrcShimSplitFamily* split;
    const BtrcShimTableFamily* table;
    const BtrcShimPopoverFamily* popover;
    const BtrcShimDialogFamily* dialog;
    const BtrcShimTabsFamily* tabs;
    const BtrcShimBackdropFamily* backdrop;
    const BtrcShimAccessibilityHooksFamily* accessibilityHooks;
    BtrcShimToolkit_connect_fn connect;
    const BtrcShimWebFamily* web;
    const BtrcShimColorFamily* color;
    const BtrcShimListFamily* list;
    const BtrcShimChildSurfaceFamily* childSurface;
    const BtrcShimSwitchFamily* switches;
    const BtrcShimPictureCropFamily* pictureCrop;
    const BtrcShimSegmentedFamily* segmented;
    const BtrcShimToolbarSearchFamily* toolbarSearch;
    const BtrcShimToolbarFocusFamily* toolbarFocus;
};

struct BtrcShimModule {
    BtrcShimModule_entry_fn entry;
};

typedef void (*BtrcShimCoreFamily_setLiveResizeCallback_fn)(BtrcShimCoreFamily_setLiveResizeCallback_arg0_fn);

struct BtrcShimCoreFamily {
    unsigned int size;
    BtrcShimCoreFamily_init_fn init;
    BtrcShimCoreFamily_error_fn error;
    BtrcShimCoreFamily_setDarkAppearance_fn setDarkAppearance;
    BtrcShimCoreFamily_setLiveResizeCallback_fn setLiveResizeCallback;
    BtrcShimCoreFamily_init_fn isMainThread;
    BtrcShimCoreFamily_ticksNS_fn ticksNS;
    BtrcShimCoreFamily_windowCreate_fn windowCreate;
    BtrcShimCoreFamily_windowDestroy_fn windowDestroy;
    BtrcShimCoreFamily_windowId_fn windowId;
    BtrcShimCoreFamily_windowShow_fn windowShow;
    BtrcShimCoreFamily_windowPresentSheet_fn windowPresentSheet;
    BtrcShimCoreFamily_windowShow_fn windowHide;
    BtrcShimCoreFamily_windowShow_fn windowIsHidden;
    BtrcShimCoreFamily_windowShow_fn windowIsMinimized;
    BtrcShimCoreFamily_windowSetTitle_fn windowSetTitle;
    BtrcShimCoreFamily_windowSetSize_fn windowSetSize;
    BtrcShimCoreFamily_windowSetSize_fn windowSetMinimumSize;
    BtrcShimCoreFamily_windowSetDarkAppearance_fn windowSetDarkAppearance;
    BtrcShimCoreFamily_windowDestroy_fn windowInheritAppearance;
    BtrcShimCoreFamily_windowWidth_fn windowWidth;
    BtrcShimCoreFamily_windowWidth_fn windowHeight;
    BtrcShimCoreFamily_windowWidth_fn windowPixelWidth;
    BtrcShimCoreFamily_windowWidth_fn windowPixelHeight;
    BtrcShimCoreFamily_windowPixelDensity_fn windowPixelDensity;
    BtrcShimCoreFamily_windowWidth_fn windowRefreshRateMillihertz;
    BtrcShimCoreFamily_windowDisplayId_fn windowDisplayId;
    BtrcShimCoreFamily_windowSafeAreaInsets_fn windowSafeAreaInsets;
    BtrcShimCoreFamily_inputModality_fn inputModality;
    BtrcShimCoreFamily_windowSetDarkAppearance_fn windowSetDisplayFrameActive;
    BtrcShimCoreFamily_windowSetCursor_fn windowSetCursor;
    BtrcShimCoreFamily_windowSetPixelCursor_fn windowSetPixelCursor;
    BtrcShimCoreFamily_windowSupportsMode_fn windowSupportsMode;
    BtrcShimCoreFamily_windowRequestMode_fn windowRequestMode;
    BtrcShimCoreFamily_windowSupportsMode_fn windowModeActive;
    BtrcShimCoreFamily_windowShowMessage_fn windowShowMessage;
    BtrcShimCoreFamily_windowConfirm_fn windowConfirm;
    BtrcShimCoreFamily_windowPrompt_fn windowPrompt;
    BtrcShimCoreFamily_windowDestroy_fn windowBeginBatchUpdates;
    BtrcShimCoreFamily_windowDestroy_fn windowEndBatchUpdates;
    BtrcShimCoreFamily_windowSetDarkAppearance_fn windowSetExtendedDynamicRange;
    BtrcShimCoreFamily_windowPixelDensity_fn windowCurrentEdrHeadroom;
    BtrcShimCoreFamily_windowPixelDensity_fn windowPotentialEdrHeadroom;
    BtrcShimCoreFamily_windowSetCursor_fn windowSetColorSpace;
    BtrcShimCoreFamily_windowShow_fn windowSupportsSoftware;
    BtrcShimCoreFamily_windowShow_fn windowShowsPictures;
    BtrcShimCoreFamily_windowShowPicture_fn windowShowPicture;
    BtrcShimCoreFamily_windowDestroy_fn windowStartTextInput;
    BtrcShimCoreFamily_windowDestroy_fn windowStopTextInput;
    BtrcShimCoreFamily_windowShow_fn windowTextInputActive;
    BtrcShimCoreFamily_windowDestroy_fn windowClearComposition;
    BtrcShimCoreFamily_windowSetTextInputArea_fn windowSetTextInputArea;
    BtrcShimCoreFamily_init_fn hasMenuBar;
    BtrcShimCoreFamily_init_fn hasContextMenus;
    BtrcShimCoreFamily_menuPresent_fn menuPresent;
    BtrcShimCoreFamily_modState_fn modState;
    BtrcShimCoreFamily_inputModality_fn touchCapability;
    BtrcShimCoreFamily_error_fn touchLimitation;
    BtrcShimCoreFamily_setClipboardText_fn setClipboardText;
    BtrcShimCoreFamily_init_fn hasClipboardText;
    BtrcShimCoreFamily_rasterizeText_fn rasterizeText;
    BtrcShimCoreFamily_freePixels_fn freePixels;
    BtrcShimCoreFamily_getClipboardText_fn getClipboardText;
    BtrcShimCoreFamily_free_fn free;
    BtrcShimCoreFamily_pollEvent_fn pollEvent;
    BtrcShimCoreFamily_waitEvent_fn waitEvent;
    BtrcShimCoreFamily_init_fn pushWake;
    BtrcShimCoreFamily_init_fn applicationActivate;
    BtrcShimCoreFamily_folderDialogOpen_fn folderDialogOpen;
    BtrcShimCoreFamily_folderDialogState_fn folderDialogState;
    BtrcShimCoreFamily_folderDialogPath_fn folderDialogPath;
    BtrcShimCoreFamily_folderDialogRelease_fn folderDialogRelease;
    BtrcShimCoreFamily_fileDialogOpen_fn fileDialogOpen;
    BtrcShimCoreFamily_fileDialogState_fn fileDialogState;
    BtrcShimCoreFamily_fileDialogPathCount_fn fileDialogPathCount;
    BtrcShimCoreFamily_fileDialogPathAt_fn fileDialogPathAt;
    BtrcShimCoreFamily_fileDialogRelease_fn fileDialogRelease;
    BtrcShimCoreFamily_inputModality_fn automationDisplay;
    BtrcShimCoreFamily_windowNamed_fn windowNamed;
    BtrcShimCoreFamily_automationSerial_fn automationSerial;
    BtrcShimCoreFamily_automationAwait_fn automationAwait;
    BtrcShimCoreFamily_automationPointer_fn automationPointer;
    BtrcShimCoreFamily_inputModality_fn automationWindows;
    BtrcShimCoreFamily_automationTextFocused_fn automationTextFocused;
    BtrcShimCoreFamily_injectClick_fn injectClick;
    BtrcShimCoreFamily_injectDrag_fn injectDrag;
    BtrcShimCoreFamily_injectScroll_fn injectScroll;
    BtrcShimCoreFamily_injectDrag_fn injectTwoFingerSwipe;
    BtrcShimCoreFamily_injectPinch_fn injectPinch;
    BtrcShimCoreFamily_injectKey_fn injectKey;
    BtrcShimCoreFamily_captureWindowRgba_fn captureWindowRgba;
    BtrcShimCoreFamily_menuDismiss_fn menuDismiss;
};

static inline bool btrcShimValidToolkitName(const char* name);

static inline bool btrcShimValidToolkitName(const char* name) {
    if ((name == NULL) || (name[0] == '\0')) {
        return false;
    }
    {
        int i = 0;
        for (; (name[i] != '\0'); ((void)(i++))) {
            char c = name[i];
            if ((i == 32) || (!(((c >= 'a') && (c <= 'z')) || ((c >= '0') && (c <= '9'))))) {
                return false;
            }
        }
    }
    return true;
}


#define BTRC_SHIM_CORE(F, V) \
	F(bool, btrcShimInit, init, (void), ()) \
	F(const char*, btrcShimError, error, (void), ()) \
	V(btrcShimSetDarkAppearance, setDarkAppearance, (bool p0), (p0)) \
	V(btrcShimSetLiveResizeCallback, setLiveResizeCallback, (BtrcShimCoreFamily_setLiveResizeCallback_arg0_fn p0), (p0)) \
	F(bool, btrcShimIsMainThread, isMainThread, (void), ()) \
	F(unsigned long long, btrcShimTicksNS, ticksNS, (void), ()) \
	F(BtrcShimWindow*, btrcShimWindowCreate, windowCreate, (const char* p0, int p1, int p2), (p0, p1, p2)) \
	V(btrcShimWindowDestroy, windowDestroy, (BtrcShimWindow* p0), (p0)) \
	F(unsigned int, btrcShimWindowId, windowId, (BtrcShimWindow* p0), (p0)) \
	F(bool, btrcShimWindowShow, windowShow, (BtrcShimWindow* p0), (p0)) \
	F(bool, btrcShimWindowPresentSheet, windowPresentSheet, (BtrcShimWindow* p0, BtrcShimWindow* p1), (p0, p1)) \
	F(bool, btrcShimWindowHide, windowHide, (BtrcShimWindow* p0), (p0)) \
	F(bool, btrcShimWindowIsHidden, windowIsHidden, (BtrcShimWindow* p0), (p0)) \
	F(bool, btrcShimWindowIsMinimized, windowIsMinimized, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowSetTitle, windowSetTitle, (BtrcShimWindow* p0, const char* p1), (p0, p1)) \
	V(btrcShimWindowSetSize, windowSetSize, (BtrcShimWindow* p0, int p1, int p2), (p0, p1, p2)) \
	V(btrcShimWindowSetMinimumSize, windowSetMinimumSize, (BtrcShimWindow* p0, int p1, int p2), (p0, p1, p2)) \
	V(btrcShimWindowSetDarkAppearance, windowSetDarkAppearance, (BtrcShimWindow* p0, bool p1), (p0, p1)) \
	V(btrcShimWindowInheritAppearance, windowInheritAppearance, (BtrcShimWindow* p0), (p0)) \
	F(int, btrcShimWindowWidth, windowWidth, (BtrcShimWindow* p0), (p0)) \
	F(int, btrcShimWindowHeight, windowHeight, (BtrcShimWindow* p0), (p0)) \
	F(int, btrcShimWindowPixelWidth, windowPixelWidth, (BtrcShimWindow* p0), (p0)) \
	F(int, btrcShimWindowPixelHeight, windowPixelHeight, (BtrcShimWindow* p0), (p0)) \
	F(double, btrcShimWindowPixelDensity, windowPixelDensity, (BtrcShimWindow* p0), (p0)) \
	F(int, btrcShimWindowRefreshRateMillihertz, windowRefreshRateMillihertz, (BtrcShimWindow* p0), (p0)) \
	F(long long, btrcShimWindowDisplayId, windowDisplayId, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowSafeAreaInsets, windowSafeAreaInsets, (BtrcShimWindow* p0, double* p1, double* p2, double* p3, double* p4), (p0, p1, p2, p3, p4)) \
	F(int, btrcShimInputModality, inputModality, (void), ()) \
	V(btrcShimWindowSetDisplayFrameActive, windowSetDisplayFrameActive, (BtrcShimWindow* p0, bool p1), (p0, p1)) \
	V(btrcShimWindowSetCursor, windowSetCursor, (BtrcShimWindow* p0, int p1), (p0, p1)) \
	F(bool, btrcShimWindowSetPixelCursor, windowSetPixelCursor, (BtrcShimWindow* p0, const unsigned char* p1, int p2, int p3, int p4, int p5, double p6), (p0, p1, p2, p3, p4, p5, p6)) \
	F(bool, btrcShimWindowSupportsMode, windowSupportsMode, (BtrcShimWindow* p0, int p1), (p0, p1)) \
	V(btrcShimWindowRequestMode, windowRequestMode, (BtrcShimWindow* p0, int p1, bool p2), (p0, p1, p2)) \
	F(bool, btrcShimWindowModeActive, windowModeActive, (BtrcShimWindow* p0, int p1), (p0, p1)) \
	V(btrcShimWindowShowMessage, windowShowMessage, (BtrcShimWindow* p0, const char* p1, const char* p2), (p0, p1, p2)) \
	F(int, btrcShimWindowConfirm, windowConfirm, (BtrcShimWindow* p0, const char* p1, const char* p2, const char* p3, int p4), (p0, p1, p2, p3, p4)) \
	F(char*, btrcShimWindowPrompt, windowPrompt, (BtrcShimWindow* p0, const char* p1, const char* p2, const char* p3, const char* p4, const char* p5, const char* p6), (p0, p1, p2, p3, p4, p5, p6)) \
	V(btrcShimWindowBeginBatchUpdates, windowBeginBatchUpdates, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowEndBatchUpdates, windowEndBatchUpdates, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowSetExtendedDynamicRange, windowSetExtendedDynamicRange, (BtrcShimWindow* p0, bool p1), (p0, p1)) \
	F(double, btrcShimWindowCurrentEdrHeadroom, windowCurrentEdrHeadroom, (BtrcShimWindow* p0), (p0)) \
	F(double, btrcShimWindowPotentialEdrHeadroom, windowPotentialEdrHeadroom, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowSetColorSpace, windowSetColorSpace, (BtrcShimWindow* p0, int p1), (p0, p1)) \
	F(bool, btrcShimWindowSupportsSoftware, windowSupportsSoftware, (BtrcShimWindow* p0), (p0)) \
	F(bool, btrcShimWindowShowsPictures, windowShowsPictures, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowShowPicture, windowShowPicture, (BtrcShimWindow* p0, const unsigned char* p1, int p2, int p3), (p0, p1, p2, p3)) \
	V(btrcShimWindowStartTextInput, windowStartTextInput, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowStopTextInput, windowStopTextInput, (BtrcShimWindow* p0), (p0)) \
	F(bool, btrcShimWindowTextInputActive, windowTextInputActive, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowClearComposition, windowClearComposition, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowSetTextInputArea, windowSetTextInputArea, (BtrcShimWindow* p0, int p1, int p2, int p3, int p4), (p0, p1, p2, p3, p4)) \
	F(bool, btrcShimHasMenuBar, hasMenuBar, (void), ()) \
	F(bool, btrcShimHasContextMenus, hasContextMenus, (void), ()) \
	F(bool, btrcShimMenuPresent, menuPresent, (BtrcShimMenu* p0, BtrcShimWindow* p1, double p2, double p3), (p0, p1, p2, p3)) \
	F(unsigned int, btrcShimModState, modState, (void), ()) \
	F(int, btrcShimTouchCapability, touchCapability, (void), ()) \
	F(const char*, btrcShimTouchLimitation, touchLimitation, (void), ()) \
	F(bool, btrcShimSetClipboardText, setClipboardText, (const char* p0), (p0)) \
	F(bool, btrcShimHasClipboardText, hasClipboardText, (void), ()) \
	F(unsigned char*, btrcShimRasterizeText, rasterizeText, (const char* p0, double p1, bool p2, int p3, int* p4, int* p5), (p0, p1, p2, p3, p4, p5)) \
	V(btrcShimFreePixels, freePixels, (unsigned char* p0), (p0)) \
	F(char*, btrcShimGetClipboardText, getClipboardText, (void), ()) \
	V(btrcShimFree, free, (char* p0), (p0)) \
	F(int, btrcShimPollEvent, pollEvent, (BtrcShimEvent* p0), (p0)) \
	F(int, btrcShimWaitEvent, waitEvent, (BtrcShimEvent* p0, int p1), (p0, p1)) \
	F(bool, btrcShimPushWake, pushWake, (void), ()) \
	F(bool, btrcShimApplicationActivate, applicationActivate, (void), ()) \
	F(BtrcShimFolderDialog*, btrcShimFolderDialogOpen, folderDialogOpen, (BtrcShimWindow* p0, const char* p1, const char* p2), (p0, p1, p2)) \
	F(int, btrcShimFolderDialogState, folderDialogState, (BtrcShimFolderDialog* p0), (p0)) \
	F(const char*, btrcShimFolderDialogPath, folderDialogPath, (const BtrcShimFolderDialog* p0), (p0)) \
	V(btrcShimFolderDialogRelease, folderDialogRelease, (BtrcShimFolderDialog* p0), (p0)) \
	F(BtrcShimFileDialog*, btrcShimFileDialogOpen, fileDialogOpen, (BtrcShimWindow* p0, int p1, const char* p2, const char* p3, const char* p4, const char* p5, bool p6), (p0, p1, p2, p3, p4, p5, p6)) \
	F(int, btrcShimFileDialogState, fileDialogState, (BtrcShimFileDialog* p0), (p0)) \
	F(int, btrcShimFileDialogPathCount, fileDialogPathCount, (const BtrcShimFileDialog* p0), (p0)) \
	F(const char*, btrcShimFileDialogPathAt, fileDialogPathAt, (const BtrcShimFileDialog* p0, int p1), (p0, p1)) \
	V(btrcShimFileDialogRelease, fileDialogRelease, (BtrcShimFileDialog* p0), (p0)) \
	F(int, btrcShimAutomationDisplay, automationDisplay, (void), ()) \
	F(unsigned int, btrcShimWindowNamed, windowNamed, (const char* p0), (p0)) \
	F(unsigned long, btrcShimAutomationSerial, automationSerial, (void), ()) \
	F(int, btrcShimAutomationAwait, automationAwait, (unsigned long p0, int p1), (p0, p1)) \
	F(int, btrcShimAutomationPointer, automationPointer, (unsigned int p0, double* p1, double* p2), (p0, p1, p2)) \
	F(int, btrcShimAutomationWindows, automationWindows, (void), ()) \
	F(int, btrcShimAutomationTextFocused, automationTextFocused, (unsigned int p0), (p0)) \
	F(bool, btrcShimInjectClick, injectClick, (unsigned int p0, double p1, double p2, int p3, int p4), (p0, p1, p2, p3, p4)) \
	F(bool, btrcShimInjectDrag, injectDrag, (unsigned int p0, double p1, double p2, double p3, double p4, int p5), (p0, p1, p2, p3, p4, p5)) \
	F(bool, btrcShimInjectScroll, injectScroll, (unsigned int p0, double p1, double p2, double p3, double p4, bool p5), (p0, p1, p2, p3, p4, p5)) \
	F(bool, btrcShimInjectTwoFingerSwipe, injectTwoFingerSwipe, (unsigned int p0, double p1, double p2, double p3, double p4, int p5), (p0, p1, p2, p3, p4, p5)) \
	F(bool, btrcShimInjectPinch, injectPinch, (unsigned int p0, double p1, double p2, double p3, int p4), (p0, p1, p2, p3, p4)) \
	F(bool, btrcShimInjectKey, injectKey, (unsigned int p0, const char* p1, const char* p2, unsigned int p3), (p0, p1, p2, p3)) \
	F(unsigned char*, btrcShimCaptureWindowRgba, captureWindowRgba, (unsigned int p0, int* p1, int* p2), (p0, p1, p2)) \
	V(btrcShimMenuDismiss, menuDismiss, (BtrcShimMenu* p0), (p0))

#define BTRC_SHIM_CONTROLS(F, V) \
	V(btrcShimControlDestroy, controlDestroy, (BtrcShimControl* p0), (p0)) \
	V(btrcShimControlSetEnabled, controlSetEnabled, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimControlSetToolTip, controlSetToolTip, (BtrcShimControl* p0, const char* p1), (p0, p1)) \
	V(btrcShimControlSetAccessibilityLabel, controlSetAccessibilityLabel, (BtrcShimControl* p0, const char* p1), (p0, p1)) \
	V(btrcShimControlFocus, controlFocus, (BtrcShimControl* p0), (p0)) \
	V(btrcShimControlSetFont, controlSetFont, (BtrcShimControl* p0, double p1, bool p2), (p0, p1, p2)) \
	F(int, btrcShimControlNaturalWidth, controlNaturalWidth, (BtrcShimControl* p0), (p0)) \
	F(int, btrcShimControlNaturalHeight, controlNaturalHeight, (BtrcShimControl* p0), (p0)) \
	F(int, btrcShimControlNaturalHeightFor, controlNaturalHeightFor, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimWindowBeginPlacement, windowBeginPlacement, (BtrcShimWindow* p0), (p0)) \
	V(btrcShimWindowPlace, windowPlace, (BtrcShimWindow* p0, BtrcShimControl* p1, double p2, double p3, double p4, double p5, double p6, double p7, double p8, double p9), (p0, p1, p2, p3, p4, p5, p6, p7, p8, p9)) \
	V(btrcShimWindowPlaceHole, windowPlaceHole, (BtrcShimWindow* p0, double p1, double p2, double p3, double p4, double p5, double p6, double p7, double p8), (p0, p1, p2, p3, p4, p5, p6, p7, p8)) \
	V(btrcShimWindowEndPlacement, windowEndPlacement, (BtrcShimWindow* p0), (p0)) \
	F(bool, btrcShimWindowDrawControls, windowDrawControls, (BtrcShimWindow* p0, unsigned char* p1, int p2, int p3), (p0, p1, p2, p3)) \
	F(BtrcShimControl*, btrcShimButtonCreate, buttonCreate, (unsigned int p0, const char* p1), (p0, p1)) \
	V(btrcShimButtonSetTitle, buttonSetTitle, (BtrcShimControl* p0, const char* p1), (p0, p1)) \
	V(btrcShimButtonSetCentered, buttonSetCentered, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimButtonBeginSymbol, buttonBeginSymbol, (BtrcShimControl* p0, double p1), (p0, p1)) \
	V(btrcShimButtonSymbolLine, buttonSymbolLine, (BtrcShimControl* p0, double p1, double p2, double p3, double p4, double p5), (p0, p1, p2, p3, p4, p5)) \
	V(btrcShimButtonSymbolTriangle, buttonSymbolTriangle, (BtrcShimControl* p0, double p1, double p2, double p3, double p4, double p5, double p6), (p0, p1, p2, p3, p4, p5, p6)) \
	V(btrcShimButtonSymbolRectangle, buttonSymbolRectangle, (BtrcShimControl* p0, double p1, double p2, double p3, double p4, double p5, double p6), (p0, p1, p2, p3, p4, p5, p6)) \
	V(btrcShimButtonSymbolCircle, buttonSymbolCircle, (BtrcShimControl* p0, double p1, double p2, double p3, double p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimButtonSetBordered, buttonSetBordered, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimButtonSetSelected, buttonSetSelected, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimButtonSetTransparent, buttonSetTransparent, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimButtonSetRole, buttonSetRole, (BtrcShimControl* p0, int p1), (p0, p1)) \
	F(BtrcShimControl*, btrcShimLabelCreate, labelCreate, (unsigned int p0, const char* p1), (p0, p1)) \
	V(btrcShimLabelSetText, labelSetText, (BtrcShimControl* p0, const char* p1), (p0, p1)) \
	V(btrcShimLabelSetSecondary, labelSetSecondary, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimLabelSetCentered, labelSetCentered, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimLabelSetWrapping, labelSetWrapping, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimLabelSetMonospacedDigits, labelSetMonospacedDigits, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimLabelSetColor, labelSetColor, (BtrcShimControl* p0, bool p1, int p2, int p3, int p4, int p5), (p0, p1, p2, p3, p4, p5)) \
	V(btrcShimLabelSetAlignment, labelSetAlignment, (BtrcShimControl* p0, int p1), (p0, p1)) \
	F(BtrcShimControl*, btrcShimSpinnerCreate, spinnerCreate, (unsigned int p0), (p0)) \
	V(btrcShimSpinnerSetRunning, spinnerSetRunning, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimSpinnerSetColor, spinnerSetColor, (BtrcShimControl* p0, bool p1, int p2, int p3, int p4, int p5), (p0, p1, p2, p3, p4, p5)) \
	F(BtrcShimControl*, btrcShimLevelCreate, levelCreate, (unsigned int p0, double p1, double p2), (p0, p1, p2)) \
	V(btrcShimLevelSetValue, levelSetValue, (BtrcShimControl* p0, double p1), (p0, p1)) \
	F(BtrcShimControl*, btrcShimSliderCreate, sliderCreate, (unsigned int p0), (p0)) \
	V(btrcShimSliderSet, sliderSet, (BtrcShimControl* p0, double p1, double p2, double p3, double p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimSliderSetAccentColor, sliderSetAccentColor, (BtrcShimControl* p0, bool p1, int p2, int p3, int p4, int p5), (p0, p1, p2, p3, p4, p5)) \
	V(btrcShimSliderSetTrackColor, sliderSetTrackColor, (BtrcShimControl* p0, bool p1, int p2, int p3, int p4, int p5), (p0, p1, p2, p3, p4, p5)) \
	F(BtrcShimControl*, btrcShimSelectCreate, selectCreate, (unsigned int p0), (p0)) \
	V(btrcShimSelectClear, selectClear, (BtrcShimControl* p0), (p0)) \
	V(btrcShimSelectAppend, selectAppend, (BtrcShimControl* p0, const char* p1, bool p2), (p0, p1, p2)) \
	V(btrcShimSelectShow, selectShow, (BtrcShimControl* p0, int p1, const char* p2, bool p3), (p0, p1, p2, p3)) \
	V(btrcShimSelectDismiss, selectDismiss, (BtrcShimControl* p0), (p0)) \
	F(int, btrcShimSelectNaturalWidth, selectNaturalWidth, (BtrcShimControl* p0), (p0)) \
	F(BtrcShimControl*, btrcShimTextCreate, textCreate, (unsigned int p0, const char* p1, const char* p2), (p0, p1, p2)) \
	V(btrcShimTextSet, textSet, (BtrcShimControl* p0, const char* p1), (p0, p1)) \
	V(btrcShimTextSetPlaceholder, textSetPlaceholder, (BtrcShimControl* p0, const char* p1), (p0, p1)) \
	V(btrcShimTextSetAlignment, textSetAlignment, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimTextSetBorderless, textSetBorderless, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	F(BtrcShimControl*, btrcShimPictureCreate, pictureCreate, (unsigned int p0), (p0)) \
	V(btrcShimPictureSet, pictureSet, (BtrcShimControl* p0, const unsigned char* p1, int p2, int p3), (p0, p1, p2, p3)) \
	F(BtrcShimControl*, btrcShimFillCreate, fillCreate, (unsigned int p0), (p0)) \
	V(btrcShimFillSet, fillSet, (BtrcShimControl* p0, int p1, int p2, int p3, int p4, double p5), (p0, p1, p2, p3, p4, p5)) \
	V(btrcShimFillSetBorder, fillSetBorder, (BtrcShimControl* p0, int p1, int p2, int p3, int p4, double p5), (p0, p1, p2, p3, p4, p5)) \
	F(BtrcShimControl*, btrcShimScrollbarCreate, scrollbarCreate, (unsigned int p0, bool p1), (p0, p1)) \
	V(btrcShimScrollbarSet, scrollbarSet, (BtrcShimControl* p0, double p1, double p2, double p3), (p0, p1, p2, p3))

#define BTRC_SHIM_SURFACE(F, V) \
	F(bool, btrcShimWindowSurfaceSource, windowSurfaceSource, (BtrcShimWindow* p0, BtrcGpuSurfaceSource* p1), (p0, p1))

#define BTRC_SHIM_CANVAS(F, V) \
	F(BtrcShimControl*, btrcShimCanvasCreate, canvasCreate, (unsigned int p0), (p0)) \
	V(btrcShimCanvasBegin, canvasBegin, (BtrcShimControl* p0), (p0)) \
	V(btrcShimCanvasNumber, canvasNumber, (BtrcShimControl* p0, double p1), (p0, p1)) \
	V(btrcShimCanvasImage, canvasImage, (BtrcShimControl* p0, const unsigned char* p1, int p2, int p3), (p0, p1, p2, p3)) \
	F(bool, btrcShimCanvasEnd, canvasEnd, (BtrcShimControl* p0), (p0))

#define BTRC_SHIM_MATERIAL(F, V) \
	F(const char*, btrcShimMaterialLimitation, materialLimitation, (void), ()) \
	F(BtrcShimControl*, btrcShimMaterialCreate, materialCreate, (unsigned int p0, int p1), (p0, p1)) \
	F(bool, btrcShimMaterialIsGlass, materialIsGlass, (BtrcShimControl* p0), (p0)) \
	F(bool, btrcShimMaterialSetTint, materialSetTint, (BtrcShimControl* p0, double p1, double p2, double p3, double p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimMaterialSetCornerRadius, materialSetCornerRadius, (BtrcShimControl* p0, double p1), (p0, p1))

#define BTRC_SHIM_SHARED_FRAME(F, V) \
	F(const char*, btrcShimFrameTransport, frameTransport, (void), ()) \
	F(BtrcShimControl*, btrcShimFrameCreate, frameCreate, (unsigned int p0), (p0)) \
	F(const char*, btrcShimFrameListen, frameListen, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimFrameDisconnect, frameDisconnect, (BtrcShimControl* p0), (p0)) \
	F(bool, btrcShimFramePresent, framePresent, (BtrcShimControl* p0), (p0)) \
	V(btrcShimFrameAnnounce, frameAnnounce, (BtrcShimControl* p0, bool p1, unsigned int p2), (p0, p1, p2)) \
	F(bool, btrcShimFrameTakeAnnouncement, frameTakeAnnouncement, (BtrcShimControl* p0), (p0)) \
	F(int, btrcShimFrameWidth, frameWidth, (BtrcShimControl* p0), (p0)) \
	F(int, btrcShimFrameHeight, frameHeight, (BtrcShimControl* p0), (p0))

#define BTRC_SHIM_ACCESSIBILITY(F, V) \
	V(btrcShimAccessibilityBegin, accessibilityBegin, (BtrcShimWindow* p0, unsigned int p1, float p2, float p3, float p4, float p5), (p0, p1, p2, p3, p4, p5)) \
	V(btrcShimAccessibilityAdd, accessibilityAdd, (BtrcShimWindow* p0, unsigned int p1, long long p2, long long p3, int p4, const char* p5, const char* p6, const char* p7, float p8, float p9, float p10, float p11, unsigned int p12, double p13, double p14, double p15), (p0, p1, p2, p3, p4, p5, p6, p7, p8, p9, p10, p11, p12, p13, p14, p15)) \
	F(bool, btrcShimAccessibilityCommit, accessibilityCommit, (BtrcShimWindow* p0, unsigned int p1), (p0, p1)) \
	V(btrcShimAccessibilityAnnounce, accessibilityAnnounce, (BtrcShimWindow* p0, const char* p1, bool p2), (p0, p1, p2)) \
	V(btrcShimAccessibilityRemove, accessibilityRemove, (BtrcShimWindow* p0, unsigned int p1), (p0, p1)) \
	F(const char*, btrcShimAccessibilityPlatformName, accessibilityPlatformName, (void), ()) \
	F(int, btrcShimAccessibilityExposedCount, accessibilityExposedCount, (BtrcShimWindow* p0, unsigned int p1), (p0, p1)) \
	F(bool, btrcShimAccessibilityRead, accessibilityRead, (BtrcShimWindow* p0, unsigned int p1, int p2), (p0, p1, p2)) \
	F(const char*, btrcShimAccessibilityReadRole, accessibilityReadRole, (void), ()) \
	F(const char*, btrcShimAccessibilityReadSubrole, accessibilityReadSubrole, (void), ()) \
	F(const char*, btrcShimAccessibilityReadLabel, accessibilityReadLabel, (void), ()) \
	F(const char*, btrcShimAccessibilityReadValue, accessibilityReadValue, (void), ()) \
	F(int, btrcShimAccessibilityReadDepth, accessibilityReadDepth, (void), ()) \
	F(bool, btrcShimAccessibilityReadEnabled, accessibilityReadEnabled, (void), ()) \
	F(bool, btrcShimAccessibilityReadFocused, accessibilityReadFocused, (void), ()) \
	F(double, btrcShimAccessibilityReadX, accessibilityReadX, (void), ()) \
	F(double, btrcShimAccessibilityReadY, accessibilityReadY, (void), ()) \
	F(double, btrcShimAccessibilityReadWidth, accessibilityReadWidth, (void), ()) \
	F(double, btrcShimAccessibilityReadHeight, accessibilityReadHeight, (void), ()) \
	F(bool, btrcShimAccessibilityPerform, accessibilityPerform, (BtrcShimWindow* p0, unsigned int p1, int p2, int p3), (p0, p1, p2, p3)) \
	F(long long, btrcShimAccessibilityKeyAt, accessibilityKeyAt, (BtrcShimWindow* p0, unsigned int p1, double p2, double p3), (p0, p1, p2, p3)) \
	F(bool, btrcShimWindowDeliverText, windowDeliverText, (BtrcShimWindow* p0, const char* p1), (p0, p1)) \
	F(bool, btrcShimWindowDeliverComposition, windowDeliverComposition, (BtrcShimWindow* p0, const char* p1, int p2, int p3), (p0, p1, p2, p3)) \
	F(bool, btrcShimWindowDeliverCommand, windowDeliverCommand, (BtrcShimWindow* p0, const char* p1), (p0, p1)) \
	F(bool, btrcShimWindowDeliverKey, windowDeliverKey, (BtrcShimWindow* p0, const char* p1, int p2), (p0, p1, p2)) \
	F(double, btrcShimWindowTextInputCaret, windowTextInputCaret, (BtrcShimWindow* p0, int p1), (p0, p1)) \
	F(const char*, btrcShimTextInputPlatformName, textInputPlatformName, (void), ())

#define BTRC_SHIM_EXTERNAL(F, V) \
	F(BtrcShimControl*, btrcShimExternalCreate, externalCreate, (unsigned int p0, void* p1, const BtrcShimExternalMethods* p2), (p0, p1, p2)) \
	F(void*, btrcShimExternalState, externalState, (BtrcShimControl* p0), (p0)) \
	V(btrcShimExternalMarkDirty, externalMarkDirty, (BtrcShimControl* p0), (p0)) \
	V(btrcShimExternalPushText, externalPushText, (BtrcShimControl* p0, unsigned int p1, int p2, const char* p3), (p0, p1, p2, p3)) \
	V(btrcShimExternalRegisterPoller, externalRegisterPoller, (BtrcShimExternalFamily_externalRegisterPoller_arg0_fn p0, void* p1), (p0, p1)) \
	F(bool, btrcShimExternalAdoptWidget, externalAdoptWidget, (BtrcShimControl* p0, void* p1), (p0, p1))

#define BTRC_SHIM_PORTAL(F, V) \
	F(BtrcShimWindowExport*, btrcShimPortalExport, portalExport, (BtrcShimWindow* p0), (p0)) \
	F(const char*, btrcShimPortalIdentifier, portalIdentifier, (BtrcShimWindowExport* p0), (p0)) \
	V(btrcShimPortalRelease, portalRelease, (BtrcShimWindowExport* p0), (p0))

#define BTRC_SHIM_HOST(F, V) \
	V(btrcShimHostBeginPlacement, hostBeginPlacement, (BtrcShimControl* p0), (p0)) \
	V(btrcShimHostPlace, hostPlace, (BtrcShimControl* p0, BtrcShimControl* p1, double p2, double p3, double p4, double p5, double p6, double p7, double p8, double p9), (p0, p1, p2, p3, p4, p5, p6, p7, p8, p9)) \
	V(btrcShimHostPlaceHole, hostPlaceHole, (BtrcShimControl* p0, double p1, double p2, double p3, double p4, double p5, double p6, double p7, double p8), (p0, p1, p2, p3, p4, p5, p6, p7, p8)) \
	V(btrcShimHostEndPlacement, hostEndPlacement, (BtrcShimControl* p0), (p0)) \
	F(double, btrcShimHostWidth, hostWidth, (BtrcShimControl* p0), (p0)) \
	F(double, btrcShimHostHeight, hostHeight, (BtrcShimControl* p0), (p0))

#define BTRC_SHIM_TOOLBAR(F, V) \
	F(BtrcShimControl*, btrcShimToolbarCreate, toolbarCreate, (BtrcShimWindow* p0, unsigned int p1), (p0, p1)) \
	V(btrcShimToolbarAddButton, toolbarAddButton, (BtrcShimControl* p0, int p1, const char* p2, const char* p3, const char* p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimToolbarAddToggle, toolbarAddToggle, (BtrcShimControl* p0, int p1, const char* p2, const char* p3, bool p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimToolbarAddMenu, toolbarAddMenu, (BtrcShimControl* p0, int p1, const char* p2, const char* p3, BtrcShimMenu* p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimToolbarAddSearch, toolbarAddSearch, (BtrcShimControl* p0, int p1, const char* p2), (p0, p1, p2)) \
	V(btrcShimToolbarAddSpace, toolbarAddSpace, (BtrcShimControl* p0, bool p1), (p0, p1)) \
	V(btrcShimToolbarAddSeparator, toolbarAddSeparator, (BtrcShimControl* p0), (p0)) \
	V(btrcShimToolbarSetItemEnabled, toolbarSetItemEnabled, (BtrcShimControl* p0, int p1, bool p2), (p0, p1, p2)) \
	V(btrcShimToolbarSetItemChecked, toolbarSetItemChecked, (BtrcShimControl* p0, int p1, bool p2), (p0, p1, p2)) \
	V(btrcShimToolbarSetItemLabel, toolbarSetItemLabel, (BtrcShimControl* p0, int p1, const char* p2), (p0, p1, p2)) \
	F(double, btrcShimToolbarContentInset, toolbarContentInset, (BtrcShimControl* p0), (p0))

#define BTRC_SHIM_SPLIT(F, V) \
	F(BtrcShimControl*, btrcShimSplitCreate, splitCreate, (BtrcShimWindow* p0, unsigned int p1, int p2), (p0, p1, p2)) \
	F(BtrcShimControl*, btrcShimSplitPane, splitPane, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimSplitSetWidths, splitSetWidths, (BtrcShimControl* p0, int p1, double p2, double p3, double p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimSplitSetCollapsed, splitSetCollapsed, (BtrcShimControl* p0, int p1, bool p2), (p0, p1, p2)) \
	F(bool, btrcShimSplitCollapsed, splitCollapsed, (BtrcShimControl* p0, int p1), (p0, p1)) \
	F(double, btrcShimSplitWidth, splitWidth, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimSplitAddItem, splitAddItem, (BtrcShimControl* p0, int p1, int p2, const char* p3, const char* p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimSplitSelectItem, splitSelectItem, (BtrcShimControl* p0, int p1), (p0, p1))

#define BTRC_SHIM_TABLE(F, V) \
	F(BtrcShimControl*, btrcShimTableCreate, tableCreate, (unsigned int p0, bool p1), (p0, p1)) \
	V(btrcShimTableAddColumn, tableAddColumn, (BtrcShimControl* p0, int p1, const char* p2, double p3, unsigned int p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimTableSetRowCount, tableSetRowCount, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimTableSetCell, tableSetCell, (BtrcShimControl* p0, int p1, int p2, const char* p3, const char* p4, bool p5), (p0, p1, p2, p3, p4, p5)) \
	V(btrcShimTableReloadRows, tableReloadRows, (BtrcShimControl* p0, int p1, int p2), (p0, p1, p2)) \
	V(btrcShimTableSetOutline, tableSetOutline, (BtrcShimControl* p0, int p1, int p2, bool p3, bool p4), (p0, p1, p2, p3, p4)) \
	V(btrcShimTableSetSelection, tableSetSelection, (BtrcShimControl* p0, int p1, int p2, bool p3), (p0, p1, p2, p3)) \
	F(int, btrcShimTableSelectedCount, tableSelectedCount, (BtrcShimControl* p0), (p0)) \
	F(int, btrcShimTableSelected, tableSelected, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimTableScrollToRow, tableScrollToRow, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimTableSetSort, tableSetSort, (BtrcShimControl* p0, int p1, bool p2), (p0, p1, p2))

#define BTRC_SHIM_POPOVER(F, V) \
	F(BtrcShimControl*, btrcShimPopoverCreate, popoverCreate, (unsigned int p0), (p0)) \
	V(btrcShimPopoverSetSize, popoverSetSize, (BtrcShimControl* p0, double p1, double p2), (p0, p1, p2)) \
	F(bool, btrcShimPopoverShow, popoverShow, (BtrcShimControl* p0, BtrcShimControl* p1, BtrcShimWindow* p2, double p3, double p4, double p5, double p6, int p7), (p0, p1, p2, p3, p4, p5, p6, p7)) \
	V(btrcShimPopoverClose, popoverClose, (BtrcShimControl* p0), (p0))

#define BTRC_SHIM_DIALOG(F, V) \
	F(BtrcShimControl*, btrcShimDialogCreate, dialogCreate, (BtrcShimWindow* p0, unsigned int p1, const char* p2), (p0, p1, p2)) \
	V(btrcShimDialogSetButtons, dialogSetButtons, (BtrcShimControl* p0, const char* p1, const char* p2, const char* p3, int p4), (p0, p1, p2, p3, p4)) \
	F(BtrcShimControl*, btrcShimDialogContent, dialogContent, (BtrcShimControl* p0), (p0)) \
	F(bool, btrcShimDialogShow, dialogShow, (BtrcShimControl* p0), (p0)) \
	V(btrcShimDialogClose, dialogClose, (BtrcShimControl* p0), (p0))

#define BTRC_SHIM_TABS(F, V) \
	F(BtrcShimControl*, btrcShimTabsCreate, tabsCreate, (unsigned int p0, int p1), (p0, p1)) \
	F(BtrcShimControl*, btrcShimTabsInsert, tabsInsert, (BtrcShimControl* p0, int p1, int p2, const char* p3, const char* p4, bool p5), (p0, p1, p2, p3, p4, p5)) \
	V(btrcShimTabsRemove, tabsRemove, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimTabsSelect, tabsSelect, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimTabsSetLabel, tabsSetLabel, (BtrcShimControl* p0, int p1, const char* p2), (p0, p1, p2)) \
	V(btrcShimTabsSetAddButton, tabsSetAddButton, (BtrcShimControl* p0, bool p1), (p0, p1))

#define BTRC_SHIM_BACKDROP(F, V) \
	F(bool, btrcShimWindowSetBackdrop, windowSetBackdrop, (BtrcShimWindow* p0, int p1), (p0, p1)) \
	F(const char*, btrcShimBackdropLimitation, backdropLimitation, (void), ())

#define BTRC_SHIM_ACCESSIBILITY_HOOKS(F, V) \
	V(btrcShimAccessibilityPublished, accessibilityPublished, (BtrcShimWindow* p0, BtrcShimAccessibleView* p1, bool p2), (p0, p1, p2)) \
	V(btrcShimAccessibilitySpeak, accessibilitySpeak, (BtrcShimWindow* p0, const char* p1, bool p2), (p0, p1, p2)) \
	F(bool, btrcShimAccessibilityPushAction, accessibilityPushAction, (BtrcShimWindow* p0, unsigned int p1, long long p2, int p3), (p0, p1, p2, p3)) \
	F(int, btrcShimAccessibilityPlatformCount, accessibilityPlatformCount, (BtrcShimWindow* p0, BtrcShimAccessibleView* p1), (p0, p1)) \
	F(bool, btrcShimAccessibilityPlatformRead, accessibilityPlatformRead, (BtrcShimWindow* p0, BtrcShimAccessibleView* p1, int p2, BtrcShimExposed* p3), (p0, p1, p2, p3)) \
	F(bool, btrcShimAccessibilityPlatformPerform, accessibilityPlatformPerform, (BtrcShimWindow* p0, BtrcShimAccessibleView* p1, int p2, int p3), (p0, p1, p2, p3)) \
	F(long long, btrcShimAccessibilityPlatformKeyAt, accessibilityPlatformKeyAt, (BtrcShimWindow* p0, BtrcShimAccessibleView* p1, double p2, double p3), (p0, p1, p2, p3))

#define BTRC_SHIM_WEB(F, V) \
	F(BtrcShimControl*, btrcShimWebCreate, webCreate, (unsigned int p0), (p0)) \
	V(btrcShimWebServeDirectory, webServeDirectory, (BtrcShimControl* p0, const char* p1), (p0, p1)) \
	V(btrcShimWebServeFiles, webServeFiles, (BtrcShimControl* p0), (p0)) \
	V(btrcShimWebServeFile, webServeFile, (BtrcShimControl* p0, const char* p1, const unsigned char* p2, unsigned long long p3), (p0, p1, p2, p3)) \
	V(btrcShimWebAllowOrigin, webAllowOrigin, (BtrcShimControl* p0, const char* p1), (p0, p1)) \
	V(btrcShimWebLoad, webLoad, (BtrcShimControl* p0, const char* p1), (p0, p1)) \
	V(btrcShimWebPost, webPost, (BtrcShimControl* p0, const char* p1), (p0, p1))

#define BTRC_SHIM_COLOR(F, V) \
	F(bool, btrcShimWindowShowColor, windowShowColor, (BtrcShimWindow* p0, int p1, int p2, int p3, int p4, int p5, int p6), (p0, p1, p2, p3, p4, p5, p6))

#define BTRC_SHIM_LIST(F, V) \
	F(BtrcShimControl*, btrcShimListCreate, listCreate, (unsigned int p0), (p0)) \
	V(btrcShimListStage, listStage, (BtrcShimControl* p0, int p1, double p2), (p0, p1, p2)) \
	V(btrcShimListReload, listReload, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimListReloadRows, listReloadRows, (BtrcShimControl* p0, int p1, int p2), (p0, p1, p2)) \
	V(btrcShimListInsert, listInsert, (BtrcShimControl* p0, int p1, int p2), (p0, p1, p2)) \
	V(btrcShimListRemove, listRemove, (BtrcShimControl* p0, int p1, int p2), (p0, p1, p2)) \
	V(btrcShimListMove, listMove, (BtrcShimControl* p0, int p1, int p2), (p0, p1, p2)) \
	V(btrcShimListScrollToRow, listScrollToRow, (BtrcShimControl* p0, int p1, int p2), (p0, p1, p2)) \
	F(int, btrcShimListFirstVisible, listFirstVisible, (BtrcShimControl* p0), (p0)) \
	F(int, btrcShimListEndVisible, listEndVisible, (BtrcShimControl* p0), (p0)) \
	V(btrcShimListBeginPlacement, listBeginPlacement, (BtrcShimControl* p0, int p1, double p2), (p0, p1, p2)) \
	V(btrcShimListPlace, listPlace, (BtrcShimControl* p0, int p1, BtrcShimControl* p2, double p3, double p4, double p5, double p6), (p0, p1, p2, p3, p4, p5, p6)) \
	V(btrcShimListEndPlacement, listEndPlacement, (BtrcShimControl* p0, int p1), (p0, p1)) \
	F(int, btrcShimListAccessibleRowCount, listAccessibleRowCount, (BtrcShimControl* p0), (p0))

#define BTRC_SHIM_CHILD_SURFACE(F, V) \
	F(BtrcShimChildSurface*, btrcShimChildSurfaceCreate, childSurfaceCreate, (BtrcShimWindow* p0), (p0)) \
	F(bool, btrcShimChildSurfaceSource, childSurfaceSource, (BtrcShimChildSurface* p0, BtrcGpuSurfaceSource* p1), (p0, p1)) \
	V(btrcShimChildSurfacePlace, childSurfacePlace, (BtrcShimChildSurface* p0, double p1, double p2, double p3, double p4, bool p5), (p0, p1, p2, p3, p4, p5)) \
	V(btrcShimChildSurfaceDestroy, childSurfaceDestroy, (BtrcShimChildSurface* p0), (p0))

#define BTRC_SHIM_SWITCH(F, V) \
	F(BtrcShimControl*, btrcShimSwitchCreate, switchCreate, (unsigned int p0, bool p1), (p0, p1)) \
	V(btrcShimSwitchSet, switchSet, (BtrcShimControl* p0, bool p1), (p0, p1))

#define BTRC_SHIM_PICTURE_CROP(F, V) \
	V(btrcShimPictureSetSourceRect, pictureSetSourceRect, (BtrcShimControl* p0, bool p1, double p2, double p3, double p4, double p5), (p0, p1, p2, p3, p4, p5))

#define BTRC_SHIM_SEGMENTED(F, V) \
	F(BtrcShimControl*, btrcShimSegmentedCreate, segmentedCreate, (unsigned int p0), (p0)) \
	V(btrcShimSegmentedClear, segmentedClear, (BtrcShimControl* p0), (p0)) \
	V(btrcShimSegmentedAppend, segmentedAppend, (BtrcShimControl* p0, const char* p1, const char* p2, bool p3), (p0, p1, p2, p3)) \
	V(btrcShimSegmentedSetSelected, segmentedSetSelected, (BtrcShimControl* p0, int p1), (p0, p1)) \
	V(btrcShimSegmentedSetSegmentIcon, segmentedSetSegmentIcon, (BtrcShimControl* p0, int p1, const char* p2), (p0, p1, p2)) \
	V(btrcShimSegmentedSetSegmentEnabled, segmentedSetSegmentEnabled, (BtrcShimControl* p0, int p1, bool p2), (p0, p1, p2))

#define BTRC_SHIM_TOOLBAR_SEARCH(F, V) \
	V(btrcShimToolbarSetSearchText, toolbarSetSearchText, (BtrcShimControl* p0, int p1, const char* p2), (p0, p1, p2))

#define BTRC_SHIM_TOOLBAR_FOCUS(F, V) \
	V(btrcShimToolbarFocusSearch, toolbarFocusSearch, (BtrcShimControl* p0, int p1), (p0, p1))

#define BTRC_SHIM_FAMILIES(X) \
	X(CORE, Core, core, "core") \
	X(CONTROLS, Controls, controls, "controls") \
	X(SURFACE, Surface, surface, "surface") \
	X(CANVAS, Canvas, canvas, "canvas") \
	X(MATERIAL, Material, material, "material") \
	X(SHARED_FRAME, SharedFrame, sharedFrame, "sharedFrame") \
	X(ACCESSIBILITY, Accessibility, accessibility, "accessibility") \
	X(EXTERNAL, External, external, "external") \
	X(PORTAL, Portal, portal, "portal") \
	X(HOST, Host, host, "host") \
	X(TOOLBAR, Toolbar, toolbar, "toolbar") \
	X(SPLIT, Split, split, "split") \
	X(TABLE, Table, table, "table") \
	X(POPOVER, Popover, popover, "popover") \
	X(DIALOG, Dialog, dialog, "dialog") \
	X(TABS, Tabs, tabs, "tabs") \
	X(BACKDROP, Backdrop, backdrop, "backdrop") \
	X(ACCESSIBILITY_HOOKS, AccessibilityHooks, accessibilityHooks, "accessibilityHooks") \
	X(WEB, Web, web, "web") \
	X(COLOR, Color, color, "color") \
	X(LIST, List, list, "list") \
	X(CHILD_SURFACE, ChildSurface, childSurface, "childSurface") \
	X(SWITCH, Switch, switches, "switch") \
	X(PICTURE_CROP, PictureCrop, pictureCrop, "pictureCrop") \
	X(SEGMENTED, Segmented, segmented, "segmented") \
	X(TOOLBAR_SEARCH, ToolbarSearch, toolbarSearch, "toolbarSearch") \
	X(TOOLBAR_FOCUS, ToolbarFocus, toolbarFocus, "toolbarFocus")

#endif
