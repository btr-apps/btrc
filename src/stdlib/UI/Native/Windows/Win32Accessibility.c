/* Drawn elements in UI Automation and drawn text input through IMM32.
 *
 * A window answers WM_GETOBJECT for UiaRootObjectId with a fragment root
 * whose fragments are the elements its drawn views committed
 * (ShimAccessibility.h). A fragment is a small object naming its window,
 * view and key; every call looks the element up again, so a fragment for an
 * element that is gone answers UIA_E_ELEMENTNOTAVAILABLE. UIAMapping.h says
 * which control type and patterns an element has. Pattern calls queue an
 * ACCESSIBILITY_ACTION event, as every other assistive request does.
 *
 * While a drawn field takes text input the window keeps its input context:
 * WM_IME_COMPOSITION reports the composition (TEXT_EDITING) and the result
 * (TEXT_INPUT), and the candidate window is placed at the drawn caret. */
#include "../Shim/ShimBuiltinNames.h"
#include "Win32ShimPrivate.h"
#include "UIAMapping.h"

#include <initguid.h>
#include <imm.h>
#include <oleauto.h>
#include <stddef.h>
#include <stdio.h>
#include <uiautomation.h>

_Static_assert(BTRC_UIA_BUTTON == UIA_ButtonControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_CHECK_BOX == UIA_CheckBoxControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_EDIT == UIA_EditControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_HYPERLINK == UIA_HyperlinkControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_IMAGE == UIA_ImageControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_LIST_ITEM == UIA_ListItemControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_LIST == UIA_ListControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_MENU_ITEM == UIA_MenuItemControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_PROGRESS_BAR == UIA_ProgressBarControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_RADIO_BUTTON == UIA_RadioButtonControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_SLIDER == UIA_SliderControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_TAB == UIA_TabControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_TAB_ITEM == UIA_TabItemControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_TEXT == UIA_TextControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_GROUP == UIA_GroupControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_WINDOW == UIA_WindowControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_PANE == UIA_PaneControlTypeId, "UIA control type");
_Static_assert(BTRC_UIA_INVOKE_PATTERN == UIA_InvokePatternId, "UIA pattern");
_Static_assert(BTRC_UIA_VALUE_PATTERN == UIA_ValuePatternId, "UIA pattern");
_Static_assert(BTRC_UIA_RANGE_VALUE_PATTERN == UIA_RangeValuePatternId, "UIA pattern");
_Static_assert(BTRC_UIA_TOGGLE_PATTERN == UIA_TogglePatternId, "UIA pattern");
_Static_assert(BTRC_UIA_TOGGLE_ON == ToggleState_On && BTRC_UIA_TOGGLE_OFF == ToggleState_Off && BTRC_UIA_TOGGLE_INDETERMINATE == ToggleState_Indeterminate, "UIA toggle state");

enum { BTRC_UIA_ELEMENT_NOT_AVAILABLE = (int)0x80040201 };

/* One drawn element, or the window's root when `root` is set. */
typedef struct BtrcUiaNode {
	IRawElementProviderSimple simple;
	IRawElementProviderFragment fragment;
	IRawElementProviderFragmentRoot fragmentRoot;
	IInvokeProvider invoke;
	IToggleProvider toggle;
	IRangeValueProvider range;
	IValueProvider value;
	LONG references;
	HWND handle;
	bool root;
	unsigned int view;
	long long key;
} BtrcUiaNode;

#define BTRC_UIA_OF(pointer, member) ((BtrcUiaNode *)((char *)(pointer) - offsetof(BtrcUiaNode, member)))

static BtrcUiaNode *btrcUiaMake(HWND handle, bool root, unsigned int view, long long key);

static void uiaRaiseStructure(BtrcUiaNode *node);
static void uiaRaiseFocus(BtrcUiaNode *node);
static void uiaRaiseToggle(BtrcUiaNode *node, int before, int after);
static void uiaRaiseRange(BtrcUiaNode *node, double before, double after);
static void uiaRaiseName(BtrcUiaNode *node, const char *before, const char *after);
static bool uiaPerformPattern(BtrcUiaNode *node, int operation, double target);

static int uiaControlType(BtrcUiaNode *node);
static void uiaStringProperty(BtrcUiaNode *node, bool localized, char *target, size_t size);
static bool uiaBoolProperty(BtrcUiaNode *node, bool focus);
static bool uiaPatternValue(BtrcUiaNode *node, int id, char *target, size_t size);
static bool uiaBounds(BtrcUiaNode *node, BtrcShimExposed *out);
static BtrcUiaNode *uiaParent(BtrcUiaNode *node);
static ULONG btrcUiaRelease(BtrcUiaNode *node);

static void btrcWinImePlace(BtrcShimWindow *window);
static void imeCancel(HIMC context) { ImmNotifyIME(context, NI_COMPOSITIONSTR, CPS_CANCEL, 0); }
static void imeAssociate(HWND handle, bool active) { ImmAssociateContextEx(handle, NULL, active ? IACE_DEFAULT : 0); }
static UINT imeScan(UINT key) { return MapVirtualKeyW(key, MAPVK_VK_TO_VSC); }
static void imeKey(HWND handle, bool down, UINT key, UINT flags) {
	SendMessageW(handle, down ? WM_KEYDOWN : WM_KEYUP, (WPARAM)key, (LPARAM)flags);
}
static void imeUnit(HWND handle, wchar_t unit, UINT flags) { SendMessageW(handle, WM_CHAR, (WPARAM)unit, (LPARAM)flags); }

#define uiaIsRoot(node) (((BtrcUiaNode *)(node))->root)
#define imeRead(context, result, output, bytes) ImmGetCompositionStringW(context, (result) ? GCS_RESULTSTR : GCS_COMPSTR, output, bytes)
#define imeNarrow(text, output, capacity) WideCharToMultiByte(CP_UTF8, 0, text, -1, output, capacity, NULL, NULL)
#define imeCursor(context) ImmGetCompositionStringW(context, GCS_CURSORPOS, NULL, 0)
#include "Win32AccessibilityPolicy.generated.h"
#undef uiaIsRoot
#undef imeRead
#undef imeCursor
#undef imeNarrow

_Static_assert(IME_START == WM_IME_STARTCOMPOSITION && IME_END == WM_IME_ENDCOMPOSITION &&
	IME_COMPOSITION == WM_IME_COMPOSITION, "IMM32 composition messages");
_Static_assert(UIA_WALK_PARENT == NavigateDirection_Parent && UIA_WALK_NEXT == NavigateDirection_NextSibling &&
	UIA_WALK_PREVIOUS == NavigateDirection_PreviousSibling && UIA_WALK_FIRST == NavigateDirection_FirstChild &&
	UIA_WALK_LAST == NavigateDirection_LastChild, "UIA navigation directions");

_Static_assert(UIA_PROP_CONTROL == UIA_ControlTypePropertyId && UIA_PROP_LOCALIZED == UIA_LocalizedControlTypePropertyId &&
	UIA_PROP_NAME == UIA_NamePropertyId && UIA_PROP_ID == UIA_AutomationIdPropertyId && UIA_PROP_HELP == UIA_HelpTextPropertyId, "UIA element properties");
_Static_assert(UIA_PROP_ENABLED == UIA_IsEnabledPropertyId && UIA_PROP_FOCUSED == UIA_HasKeyboardFocusPropertyId &&
	UIA_PROP_FOCUSABLE == UIA_IsKeyboardFocusablePropertyId, "UIA focus properties");
_Static_assert(UIA_PROP_CONTROL_ELEMENT == UIA_IsControlElementPropertyId && UIA_PROP_CONTENT_ELEMENT == UIA_IsContentElementPropertyId &&
	UIA_PROP_DIALOG == UIA_IsDialogPropertyId && UIA_PROP_HEADING == UIA_HeadingLevelPropertyId &&
	UIA_PROP_DESCRIPTION == UIA_ProviderDescriptionPropertyId, "UIA provider properties");

static UiaTarget btrcUiaResolve(BtrcUiaNode *node) {
	return uiaResolve(node->handle, node->root, node->view, node->key);
}

static IRawElementProviderFragment *btrcUiaFragmentOf(HWND handle, UiaPick pick) {
	BtrcUiaNode *made = btrcUiaMake(handle, false, pick.view->view, pick.element->key);
	return made == NULL ? NULL : &made->fragment;
}

static IRawElementProviderFragment *btrcUiaRootFragment(HWND handle) {
	BtrcUiaNode *made = btrcUiaMake(handle, true, 0u, -1);
	return made == NULL ? NULL : &made->fragment;
}

/* IUnknown, shared by every interface of a node. */
static HRESULT btrcUiaQuery(BtrcUiaNode *node, REFIID identity, void **object) {
	*object = NULL;
	if (IsEqualIID(identity, &IID_IUnknown) || IsEqualIID(identity, &IID_IRawElementProviderSimple)) { *object = &node->simple; }
	else if (IsEqualIID(identity, &IID_IRawElementProviderFragment)) { *object = &node->fragment; }
	else if (node->root && IsEqualIID(identity, &IID_IRawElementProviderFragmentRoot)) { *object = &node->fragmentRoot; }
	else if (!node->root) {
		BtrcShimAccessible *element = btrcUiaResolve(node).element;
		int role = element == NULL ? -1 : element->role;
		if (IsEqualIID(identity, &IID_IInvokeProvider) && btrcUiaSupports(role, BTRC_UIA_INVOKE_PATTERN)) { *object = &node->invoke; }
		else if (IsEqualIID(identity, &IID_IToggleProvider) && btrcUiaSupports(role, BTRC_UIA_TOGGLE_PATTERN)) { *object = &node->toggle; }
		else if (IsEqualIID(identity, &IID_IRangeValueProvider) && btrcUiaSupports(role, BTRC_UIA_RANGE_VALUE_PATTERN)) { *object = &node->range; }
		else if (IsEqualIID(identity, &IID_IValueProvider) && btrcUiaSupports(role, BTRC_UIA_VALUE_PATTERN)) { *object = &node->value; }
	}
	if (*object == NULL) { return E_NOINTERFACE; }
	InterlockedIncrement(&node->references);
	return S_OK;
}

static ULONG btrcUiaAddRef(BtrcUiaNode *node) { return (ULONG)InterlockedIncrement(&node->references); }

static ULONG btrcUiaRelease(BtrcUiaNode *node) {
	LONG left = InterlockedDecrement(&node->references);
	if (left == 0) { free(node); }
	return (ULONG)left;
}

#define BTRC_UIA_UNKNOWN(prefix, type, member) \
	static HRESULT STDMETHODCALLTYPE prefix##Query(type *self, REFIID identity, void **object) { return btrcUiaQuery(BTRC_UIA_OF(self, member), identity, object); } \
	static ULONG STDMETHODCALLTYPE prefix##AddRef(type *self) { return btrcUiaAddRef(BTRC_UIA_OF(self, member)); } \
	static ULONG STDMETHODCALLTYPE prefix##Release(type *self) { return btrcUiaRelease(BTRC_UIA_OF(self, member)); }

BTRC_UIA_UNKNOWN(btrcUiaSimple, IRawElementProviderSimple, simple)
BTRC_UIA_UNKNOWN(btrcUiaFragment, IRawElementProviderFragment, fragment)
BTRC_UIA_UNKNOWN(btrcUiaFragmentRoot, IRawElementProviderFragmentRoot, fragmentRoot)
BTRC_UIA_UNKNOWN(btrcUiaInvoke, IInvokeProvider, invoke)
BTRC_UIA_UNKNOWN(btrcUiaToggle, IToggleProvider, toggle)
BTRC_UIA_UNKNOWN(btrcUiaRange, IRangeValueProvider, range)
BTRC_UIA_UNKNOWN(btrcUiaValue, IValueProvider, value)

/* IRawElementProviderSimple. */
static HRESULT STDMETHODCALLTYPE btrcUiaOptions(IRawElementProviderSimple *self, enum ProviderOptions *options) {
	(void)self;
	*options = ProviderOptions_ServerSideProvider;
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcUiaPattern(IRawElementProviderSimple *self, PATTERNID pattern, IUnknown **provider) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, simple);
	*provider = NULL;
	if (node->root) { return S_OK; }
	BtrcShimAccessible *element = btrcUiaResolve(node).element;
	if (element == NULL) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; }
	if (!btrcUiaSupports(element->role, (int)pattern)) { return S_OK; }
	if (pattern == UIA_InvokePatternId) { *provider = (IUnknown *)&node->invoke; }
	else if (pattern == UIA_TogglePatternId) { *provider = (IUnknown *)&node->toggle; }
	else if (pattern == UIA_RangeValuePatternId) { *provider = (IUnknown *)&node->range; }
	else { *provider = (IUnknown *)&node->value; }
	btrcUiaAddRef(node);
	return S_OK;
}

static void btrcUiaString(VARIANT *out, const char *text) {
	wchar_t *wide = btrcWinWide(text);
	out->vt = VT_BSTR;
	out->bstrVal = SysAllocString(wide != NULL ? wide : L"");
	free(wide);
	if (out->bstrVal == NULL) { out->vt = VT_EMPTY; }
}

static HRESULT STDMETHODCALLTYPE btrcUiaProperty(IRawElementProviderSimple *self, PROPERTYID property, VARIANT *out) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, simple);
	VariantInit(out);
	if (node->root) { return S_OK; }
	BtrcShimAccessible *element = btrcUiaResolve(node).element;
	if (element == NULL) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; }
	UiaProperty value = uiaProperty(element, property);
	switch (value.kind) {
	case UIA_INTEGER: out->vt = VT_I4; out->lVal = value.number; break;
	case UIA_BOOLEAN: out->vt = VT_BOOL; out->boolVal = value.number ? VARIANT_TRUE : VARIANT_FALSE; break;
	case UIA_TEXT_VALUE: btrcUiaString(out, value.text); break;
	case UIA_IDENTITY: {
		char identity[64];
		snprintf(identity, sizeof identity, "drawn-%u-%lld", node->view, element->key);
		btrcUiaString(out, identity);
		break;
	}
	default: break;
	}
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcUiaHost(IRawElementProviderSimple *self, IRawElementProviderSimple **host) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, simple);
	*host = NULL;
	return node->root ? UiaHostProviderFromHwnd(node->handle, host) : S_OK;
}

/* IRawElementProviderFragment. */
static HRESULT STDMETHODCALLTYPE btrcUiaNavigate(IRawElementProviderFragment *self, enum NavigateDirection direction, IRawElementProviderFragment **found) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, fragment);
	*found = NULL;
	UiaTarget target = btrcUiaResolve(node);
	if (!target.available) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; }
	UiaPick pick = uia_navigate(target.window, btrcShimAccessibleViews(target.window), target.view, target.element, direction);
	if (pick.root) { *found = btrcUiaRootFragment(node->handle); }
	else if (pick.view != NULL) { *found = btrcUiaFragmentOf(node->handle, pick); }
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcUiaRuntimeId(IRawElementProviderFragment *self, SAFEARRAY **identity) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, fragment);
	*identity = NULL;
	if (node->root) { return S_OK; }
	if (!btrcUiaResolve(node).available) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; }
	UiaKey key = uia_split_key(node->key);
	int parts[4] = {UiaAppendRuntimeId, (int)node->view, key.low, key.high};
	SAFEARRAY *array = SafeArrayCreateVector(VT_I4, 0, 4);
	if (array == NULL) { return E_OUTOFMEMORY; }
	for (LONG index = 0; index < 4; index++) { SafeArrayPutElement(array, &index, &parts[index]); }
	*identity = array;
	return S_OK;
}

/* A rectangle in window points, on the screen in pixels. */
static struct UiaRect btrcUiaScreenRect(HWND handle, double x, double y, double width, double height) {
	double scale = btrcWinScale(handle);
	POINT origin = {0, 0};
	ClientToScreen(handle, &origin);
	UiaBox box = uia_screen(scale, origin.x, origin.y, x, y, width, height);
	return (struct UiaRect){box.left, box.top, box.width, box.height};
}

static HRESULT STDMETHODCALLTYPE btrcUiaBounds(IRawElementProviderFragment *self, struct UiaRect *rect) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, fragment);
	memset(rect, 0, sizeof *rect);
	if (node->root) { return S_OK; }
	BtrcShimAccessible *element = btrcUiaResolve(node).element;
	if (element == NULL) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; }
	*rect = btrcUiaScreenRect(node->handle, element->x, element->y, element->width, element->height);
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcUiaEmbedded(IRawElementProviderFragment *self, SAFEARRAY **roots) {
	(void)self;
	*roots = NULL;
	return S_OK;
}

static HRESULT btrcUiaRequest(BtrcUiaNode *node, int request, double value) {
	switch (uiaRequest(btrcUiaResolve(node), request, value)) {
	case UIA_DONE: return S_OK;
	case UIA_GONE: return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE;
	case UIA_DISABLED: return (HRESULT)UIA_E_ELEMENTNOTENABLED;
	case UIA_INVALID_VALUE: return E_INVALIDARG;
	default: return (HRESULT)UIA_E_INVALIDOPERATION;
	}
}

static HRESULT STDMETHODCALLTYPE btrcUiaSetFocus(IRawElementProviderFragment *self) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, fragment);
	if (node->root) { return S_OK; }
	return btrcUiaRequest(node, UIA_REQUEST_FOCUS, 0.0);
}

static HRESULT STDMETHODCALLTYPE btrcUiaRootOf(IRawElementProviderFragment *self, IRawElementProviderFragmentRoot **root) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, fragment);
	BtrcUiaNode *made = btrcUiaMake(node->handle, true, 0u, -1);
	*root = made == NULL ? NULL : &made->fragmentRoot;
	return made == NULL ? E_OUTOFMEMORY : S_OK;
}

/* IRawElementProviderFragmentRoot: x and y are screen pixels. */
static HRESULT STDMETHODCALLTYPE btrcUiaFromPoint(IRawElementProviderFragmentRoot *self, double x, double y, IRawElementProviderFragment **found) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, fragmentRoot);
	*found = NULL;
	BtrcShimWindow *window = btrcWinWindowOf(node->handle);
	if (window == NULL) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; }
	POINT origin = {0, 0};
	ClientToScreen(node->handle, &origin);
	UiaBox point = uia_local(btrcWinScale(node->handle), origin.x, origin.y, x, y, 0.0, 0.0);
	UiaPick pick = uia_find(window, btrcShimAccessibleViews(window), false, point.left, point.top);
	if (pick.view != NULL) { *found = btrcUiaFragmentOf(node->handle, pick); }
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcUiaGetFocus(IRawElementProviderFragmentRoot *self, IRawElementProviderFragment **found) {
	BtrcUiaNode *node = BTRC_UIA_OF(self, fragmentRoot);
	*found = NULL;
	BtrcShimWindow *window = btrcWinWindowOf(node->handle);
	if (window == NULL) { return S_OK; }
	UiaPick pick = uia_find(window, btrcShimAccessibleViews(window), true, 0.0, 0.0);
	if (pick.view != NULL) { *found = btrcUiaFragmentOf(node->handle, pick); }
	return S_OK;
}

/* The patterns. */
static HRESULT STDMETHODCALLTYPE btrcUiaInvokeCall(IInvokeProvider *self) {
	return btrcUiaRequest(BTRC_UIA_OF(self, invoke), UIA_REQUEST_PRESS, 0.0);
}

static HRESULT STDMETHODCALLTYPE btrcUiaToggleCall(IToggleProvider *self) {
	return btrcUiaRequest(BTRC_UIA_OF(self, toggle), UIA_REQUEST_PRESS, 0.0);
}

static HRESULT STDMETHODCALLTYPE btrcUiaToggleGet(IToggleProvider *self, enum ToggleState *state) {
	BtrcShimAccessible *element = btrcUiaResolve(BTRC_UIA_OF(self, toggle)).element;
	if (element == NULL) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; }
	*state = (enum ToggleState)btrcUiaToggleState(element->state);
	return S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcUiaRangeSet(IRangeValueProvider *self, double value) {
	return btrcUiaRequest(BTRC_UIA_OF(self, range), UIA_REQUEST_VALUE, value);
}

#define BTRC_UIA_RANGE_GETTER(name, expression) \
	static HRESULT STDMETHODCALLTYPE name(IRangeValueProvider *self, double *out) { \
		BtrcShimAccessible *element = btrcUiaResolve(BTRC_UIA_OF(self, range)).element; \
		if (element == NULL) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; } \
		*out = (expression); \
		return S_OK; \
	}

BTRC_UIA_RANGE_GETTER(btrcUiaRangeValue, element->current)
BTRC_UIA_RANGE_GETTER(btrcUiaRangeMaximum, element->maximum)
BTRC_UIA_RANGE_GETTER(btrcUiaRangeMinimum, element->minimum)
BTRC_UIA_RANGE_GETTER(btrcUiaRangeLarge, btrcUiaRangeStep(element))
BTRC_UIA_RANGE_GETTER(btrcUiaRangeSmall, btrcUiaRangeStep(element))

static HRESULT STDMETHODCALLTYPE btrcUiaRangeReadOnlyGet(IRangeValueProvider *self, WINBOOL *readOnly) {
	BtrcShimAccessible *element = btrcUiaResolve(BTRC_UIA_OF(self, range)).element;
	if (element == NULL) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; }
	*readOnly = btrcUiaRangeReadOnly(element) ? TRUE : FALSE;
	return S_OK;
}

/* A drawn field's text is the field's to change, through text input. */
static HRESULT STDMETHODCALLTYPE btrcUiaValueSet(IValueProvider *self, LPCWSTR value) {
	(void)self;
	(void)value;
	return (HRESULT)UIA_E_INVALIDOPERATION;
}

static HRESULT STDMETHODCALLTYPE btrcUiaValueGet(IValueProvider *self, BSTR *value) {
	BtrcShimAccessible *element = btrcUiaResolve(BTRC_UIA_OF(self, value)).element;
	*value = NULL;
	if (element == NULL) { return (HRESULT)BTRC_UIA_ELEMENT_NOT_AVAILABLE; }
	wchar_t *wide = btrcWinWide(element->value);
	*value = SysAllocString(wide != NULL ? wide : L"");
	free(wide);
	return *value == NULL ? E_OUTOFMEMORY : S_OK;
}

static HRESULT STDMETHODCALLTYPE btrcUiaValueReadOnly(IValueProvider *self, WINBOOL *readOnly) {
	(void)self;
	*readOnly = TRUE;
	return S_OK;
}

static const IRawElementProviderSimpleVtbl btrcUiaSimpleTable = {btrcUiaSimpleQuery, btrcUiaSimpleAddRef, btrcUiaSimpleRelease, btrcUiaOptions, btrcUiaPattern, btrcUiaProperty, btrcUiaHost};
static const IRawElementProviderFragmentVtbl btrcUiaFragmentTable = {btrcUiaFragmentQuery, btrcUiaFragmentAddRef, btrcUiaFragmentRelease, btrcUiaNavigate, btrcUiaRuntimeId, btrcUiaBounds, btrcUiaEmbedded, btrcUiaSetFocus, btrcUiaRootOf};
static const IRawElementProviderFragmentRootVtbl btrcUiaFragmentRootTable = {btrcUiaFragmentRootQuery, btrcUiaFragmentRootAddRef, btrcUiaFragmentRootRelease, btrcUiaFromPoint, btrcUiaGetFocus};
static const IInvokeProviderVtbl btrcUiaInvokeTable = {btrcUiaInvokeQuery, btrcUiaInvokeAddRef, btrcUiaInvokeRelease, btrcUiaInvokeCall};
static const IToggleProviderVtbl btrcUiaToggleTable = {btrcUiaToggleQuery, btrcUiaToggleAddRef, btrcUiaToggleRelease, btrcUiaToggleCall, btrcUiaToggleGet};
static const IRangeValueProviderVtbl btrcUiaRangeTable = {btrcUiaRangeQuery, btrcUiaRangeAddRef, btrcUiaRangeRelease, btrcUiaRangeSet, btrcUiaRangeValue, btrcUiaRangeReadOnlyGet, btrcUiaRangeMaximum, btrcUiaRangeMinimum, btrcUiaRangeLarge, btrcUiaRangeSmall};
static const IValueProviderVtbl btrcUiaValueTable = {btrcUiaValueQuery, btrcUiaValueAddRef, btrcUiaValueRelease, btrcUiaValueSet, btrcUiaValueGet, btrcUiaValueReadOnly};

static BtrcUiaNode *btrcUiaMake(HWND handle, bool root, unsigned int view, long long key) {
	BtrcUiaNode *node = (BtrcUiaNode *)calloc(1, sizeof *node);
	if (node == NULL) { return NULL; }
	node->simple.lpVtbl = (IRawElementProviderSimpleVtbl *)&btrcUiaSimpleTable;
	node->fragment.lpVtbl = (IRawElementProviderFragmentVtbl *)&btrcUiaFragmentTable;
	node->fragmentRoot.lpVtbl = (IRawElementProviderFragmentRootVtbl *)&btrcUiaFragmentRootTable;
	node->invoke.lpVtbl = (IInvokeProviderVtbl *)&btrcUiaInvokeTable;
	node->toggle.lpVtbl = (IToggleProviderVtbl *)&btrcUiaToggleTable;
	node->range.lpVtbl = (IRangeValueProviderVtbl *)&btrcUiaRangeTable;
	node->value.lpVtbl = (IValueProviderVtbl *)&btrcUiaValueTable;
	node->references = 1;
	node->handle = handle;
	node->root = root;
	node->view = view;
	node->key = key;
	return node;
}

/* WM_GETOBJECT on a window: its fragment root for UI Automation. */
bool btrcWinAccessibilityObject(BtrcShimWindow *window, WPARAM wide, LPARAM value, LRESULT *result) {
	if ((LONG)value != UiaRootObjectId || btrcShimAccessibleViews(window) == NULL) { return false; }
	BtrcUiaNode *root = btrcUiaMake(window->handle, true, 0u, -1);
	if (root == NULL) { return false; }
	*result = UiaReturnRawElementProvider(window->handle, wide, value, &root->simple);
	btrcUiaRelease(root);
	return true;
}

/* The backend side of ShimAccessibility.h. */
static void uiaRaiseStructure(BtrcUiaNode *node) {
	int identity[1] = {0};
	UiaRaiseStructureChangedEvent(&node->simple, StructureChangeType_ChildrenInvalidated, identity, 0);
}

static void uiaRaiseFocus(BtrcUiaNode *node) {
	UiaRaiseAutomationEvent(&node->simple, UIA_AutomationFocusChangedEventId);
}

static void uiaRaiseToggle(BtrcUiaNode *node, int old, int now) {
	VARIANT before, after;
	VariantInit(&before);
	VariantInit(&after);
	before.vt = VT_I4; before.lVal = old;
	after.vt = VT_I4; after.lVal = now;
	UiaRaiseAutomationPropertyChangedEvent(&node->simple, UIA_ToggleToggleStatePropertyId, before, after);
}

static void uiaRaiseRange(BtrcUiaNode *node, double old, double now) {
	VARIANT before, after;
	VariantInit(&before);
	VariantInit(&after);
	before.vt = VT_R8; before.dblVal = old;
	after.vt = VT_R8; after.dblVal = now;
	UiaRaiseAutomationPropertyChangedEvent(&node->simple, UIA_RangeValueValuePropertyId, before, after);
}

static void uiaRaiseName(BtrcUiaNode *node, const char *old, const char *now) {
	VARIANT before, after;
	VariantInit(&before);
	VariantInit(&after);
	btrcUiaString(&before, old);
	btrcUiaString(&after, now);
	UiaRaiseAutomationPropertyChangedEvent(&node->simple, UIA_NamePropertyId, before, after);
	VariantClear(&before);
	VariantClear(&after);
}

void btrcShimAccessibilityPublished(BtrcShimWindow *window, BtrcShimAccessibleView *view, bool removed) {
	uia_publish(window, view, removed, BTRC_UIA_TOGGLE_PATTERN, BTRC_UIA_RANGE_VALUE_PATTERN);
}

void btrcShimAccessibilitySpeak(BtrcShimWindow *window, const char *text, bool assertive) {
	if (!UiaClientsAreListening()) { return; }
	BtrcUiaNode *root = btrcUiaMake(window->handle, true, 0u, -1);
	wchar_t *wide = btrcWinWide(text);
	BSTR spoken = SysAllocString(wide != NULL ? wide : L"");
	BSTR activity = SysAllocString(L"btrc.announcement");
	if (root != NULL && spoken != NULL && activity != NULL) {
		UiaRaiseNotificationEvent(&root->simple, NotificationKind_Other, assertive ? NotificationProcessing_ImportantMostRecent : NotificationProcessing_MostRecent, spoken, activity);
	}
	SysFreeString(spoken);
	SysFreeString(activity);
	free(wide);
	if (root != NULL) { btrcUiaRelease(root); }
}

bool btrcShimAccessibilityPushAction(BtrcShimWindow *window, unsigned int view, long long key, int action) {
	return uiaPushAction(window, view, key, action);
}

const char *btrcShimAccessibilityPlatformName(void) { return "UI Automation"; }

int btrcShimAccessibilityPlatformCount(BtrcShimWindow *window, BtrcShimAccessibleView *view) {
	(void)window;
	return view->count;
}

static int uiaControlType(BtrcUiaNode *node) {
	IRawElementProviderSimple *simple = &node->simple;
	VARIANT value;
	return SUCCEEDED(simple->lpVtbl->GetPropertyValue(simple, UIA_ControlTypePropertyId, &value)) &&
		value.vt == VT_I4 ? (int)value.lVal : -1;
}

static void uiaStringProperty(BtrcUiaNode *node, bool localized, char *target, size_t size) {
	IRawElementProviderSimple *simple = &node->simple;
	PROPERTYID property = localized ? UIA_LocalizedControlTypePropertyId : UIA_NamePropertyId;
	VARIANT value;
	if (SUCCEEDED(simple->lpVtbl->GetPropertyValue(simple, property, &value)) && value.vt == VT_BSTR) {
		char *narrow = btrcWinNarrow(value.bstrVal);
		btrcShimAccessibleCopy(target, size, narrow != NULL ? narrow : "");
		free(narrow);
		VariantClear(&value);
	}
}

static bool uiaBoolProperty(BtrcUiaNode *node, bool focus) {
	IRawElementProviderSimple *simple = &node->simple;
	PROPERTYID property = focus ? UIA_HasKeyboardFocusPropertyId : UIA_IsEnabledPropertyId;
	VARIANT value;
	return SUCCEEDED(simple->lpVtbl->GetPropertyValue(simple, property, &value)) &&
		value.vt == VT_BOOL && value.boolVal == VARIANT_TRUE;
}

static bool uiaPatternValue(BtrcUiaNode *node, int id, char *target, size_t size) {
	IRawElementProviderSimple *simple = &node->simple;
	IUnknown *pattern = NULL;
	if (id != UIA_RangeValuePatternId && id != UIA_TogglePatternId && id != UIA_ValuePatternId) { return false; }
	if (FAILED(simple->lpVtbl->GetPatternProvider(simple, id, &pattern)) || pattern == NULL) { return false; }
	if (id == UIA_RangeValuePatternId) {
		IRangeValueProvider *range = (IRangeValueProvider *)pattern;
		double current = 0.0;
		range->lpVtbl->get_Value(range, &current);
		snprintf(target, size, "%g", current);
		range->lpVtbl->Release(range);
	} else if (id == UIA_TogglePatternId) {
		IToggleProvider *toggle = (IToggleProvider *)pattern;
		enum ToggleState state = ToggleState_Off;
		toggle->lpVtbl->get_ToggleState(toggle, &state);
		snprintf(target, size, "%d", (int)state);
		toggle->lpVtbl->Release(toggle);
	} else {
		IValueProvider *field = (IValueProvider *)pattern;
		BSTR text = NULL;
		if (SUCCEEDED(field->lpVtbl->get_Value(field, &text)) && text != NULL) {
			char *narrow = btrcWinNarrow(text);
			btrcShimAccessibleCopy(target, size, narrow != NULL ? narrow : "");
			free(narrow);
			SysFreeString(text);
		}
		field->lpVtbl->Release(field);
	}
	return true;
}

static bool uiaBounds(BtrcUiaNode *node, BtrcShimExposed *out) {
	struct UiaRect rect;
	if (FAILED(node->fragment.lpVtbl->get_BoundingRectangle(&node->fragment, &rect))) { return false; }
	POINT origin = {0, 0};
	ClientToScreen(node->handle, &origin);
	UiaBox box = uia_local(btrcWinScale(node->handle), origin.x, origin.y,
		rect.left, rect.top, rect.width, rect.height);
	out->x = box.left;
	out->y = box.top;
	out->width = box.width;
	out->height = box.height;
	return true;
}

static BtrcUiaNode *uiaParent(BtrcUiaNode *node) {
	IRawElementProviderFragment *walk = &node->fragment;
	IRawElementProviderFragment *parent = NULL;
	if (FAILED(walk->lpVtbl->Navigate(walk, NavigateDirection_Parent, &parent)) || parent == NULL) { return NULL; }
	return BTRC_UIA_OF(parent, fragment);
}

/* Reads the element back through its provider's own interfaces. */
bool btrcShimAccessibilityPlatformRead(BtrcShimWindow *window, BtrcShimAccessibleView *view, int index, BtrcShimExposed *out) {
	return uiaReadAt(window, view, index, out);
}

static bool uiaPerformPattern(BtrcUiaNode *node, int operation, double target) {
	switch (operation) {
	case BTRC_UIA_OP_INVOKE: return SUCCEEDED(node->invoke.lpVtbl->Invoke(&node->invoke));
	case BTRC_UIA_OP_TOGGLE: return SUCCEEDED(node->toggle.lpVtbl->Toggle(&node->toggle));
	case BTRC_UIA_OP_ADJUST: return SUCCEEDED(node->range.lpVtbl->SetValue(&node->range, target));
	case BTRC_UIA_OP_FOCUS: return SUCCEEDED(node->fragment.lpVtbl->SetFocus(&node->fragment));
	default: return false;
	}
}

bool btrcShimAccessibilityPlatformPerform(BtrcShimWindow *window, BtrcShimAccessibleView *view, int index, int action) {
	return uiaPerform(window, view, index, action);
}

long long btrcShimAccessibilityPlatformKeyAt(BtrcShimWindow *window, BtrcShimAccessibleView *view, double x, double y) {
	BtrcUiaNode *root = btrcUiaMake(window->handle, true, 0u, -1);
	if (root == NULL) { return -1; }
	struct UiaRect screen = btrcUiaScreenRect(window->handle, x, y, 0.0, 0.0);
	IRawElementProviderFragment *found = NULL;
	long long key = -1;
	if (SUCCEEDED(root->fragmentRoot.lpVtbl->ElementProviderFromPoint(&root->fragmentRoot, screen.left + 0.5, screen.top + 0.5, &found)) && found != NULL) {
		BtrcUiaNode *hit = BTRC_UIA_OF(found, fragment);
		if (hit->view == view->view) { key = hit->key; }
		found->lpVtbl->Release(found);
	}
	btrcUiaRelease(root);
	return key;
}

/* Text input through IMM32. */
const char *btrcShimTextInputPlatformName(void) { return "IMM32"; }

static void btrcWinImePlace(BtrcShimWindow *window) {
	HIMC context = ImmGetContext(window->handle);
	if (context == NULL) { return; }
	RECT area = window->textArea;
	COMPOSITIONFORM composition = {CFS_POINT, {area.left, area.top}, {0, 0, 0, 0}};
	ImmSetCompositionWindow(context, &composition);
	CANDIDATEFORM candidate = {0, CFS_EXCLUDE, {area.left, area.bottom}, area};
	ImmSetCandidateWindow(context, &candidate);
	ImmReleaseContext(window->handle, context);
}

void btrcShimWindowStartTextInput(BtrcShimWindow *window) {
	imeActive(window, true);
}

void btrcShimWindowStopTextInput(BtrcShimWindow *window) {
	imeActive(window, false);
}

bool btrcShimWindowTextInputActive(BtrcShimWindow *window) { return window->textInput; }

void btrcShimWindowClearComposition(BtrcShimWindow *window) {
	imeClear(window);
}

/* x, y, width and height in window points. */
void btrcShimWindowSetTextInputArea(BtrcShimWindow *window, int x, int y, int width, int height) {
	ImeRect area = imeArea(btrcWinScale(window->handle), x, y, width, height);
	window->textArea = (RECT){area.left, area.top, area.right, area.bottom};
	if (window->textInput) { btrcWinImePlace(window); }
}

/* The IME messages of a window taking drawn text input; true when handled. */
bool btrcWinImeMessage(BtrcShimWindow *window, UINT message, WPARAM wide, LPARAM value, LRESULT *result) {
	(void)wide;
	bool handled = imeMessage(window, message, (value & GCS_RESULTSTR) != 0,
		(value & GCS_COMPSTR) != 0, (value & GCS_CURSORPOS) != 0);
	if (handled) { *result = 0; }
	return handled;
}

/* The deliver calls: what WM_IME_COMPOSITION or a key would queue. */
bool btrcShimWindowDeliverText(BtrcShimWindow *window, const char *text) {
	return imeDeliver(window, text, true, 0);
}

bool btrcShimWindowDeliverComposition(BtrcShimWindow *window, const char *text, int start, int length) {
	(void)length;
	return imeDeliver(window, text, false, start);
}

bool btrcShimWindowDeliverCommand(BtrcShimWindow *window, const char *name) {
	return imeCommand(window, name);
}

/* `keyCode` is a virtual-key code; the window procedure itself runs the
 * key down, the character it types and the key up. */
bool btrcShimWindowDeliverKey(BtrcShimWindow *window, const char *characters, int keyCode) {
	return imeDeliverKey(window, characters, keyCode);
}

/* The candidate window's exclusion rectangle, on the screen in pixels. */
double btrcShimWindowTextInputCaret(BtrcShimWindow *window, int component) {
	POINT origin = {0, 0};
	ClientToScreen(window->handle, &origin);
	RECT area = window->textArea;
	return imeComponent(component, origin.x, origin.y, area.left, area.top, area.right, area.bottom);
}
