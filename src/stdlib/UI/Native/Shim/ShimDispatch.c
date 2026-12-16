/* The shim's functions on a platform with more than one toolkit: each one
 * forwards to the chosen toolkit's table (ShimToolkit.h). The choice is made
 * once, by btrcShimToolkitUse or, failing that, by btrcShimInit taking the
 * linked-in toolkit. Before then every call reaches the linked-in toolkit
 * without choosing it, as it did when it was the only one. */
#if defined(_WIN32)
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#else
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <dlfcn.h>
#include <limits.h>
#include <unistd.h>
#endif
#include <stdatomic.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ShimToolkit.h"
#include "ShimSelection.h"

/* The linked-in toolkit (Linux/Wayland/Toolkit.c, Windows/Win32Toolkit.c). */
extern const BtrcShimToolkit btrcShimBuiltinToolkit;
/* What the program offers modules (Shim/ShimAccessibility.c). */
extern const BtrcShimHostServices btrcShimHostServices;

static _Atomic(const BtrcShimToolkit*) chosenToolkit;
/* Big enough for any module path the loader builds, plus the reason. */
static char lastError[8192];

static inline char* dispatchError(void) { return lastError; }
static inline size_t dispatchErrorCapacity(void) { return sizeof lastError; }
static inline const BtrcShimToolkit* dispatchChosen(void) { return atomic_load(&chosenToolkit); }
static inline const BtrcShimToolkit* dispatchBuiltin(void) { return &btrcShimBuiltinToolkit; }
static inline void dispatchChoose(const BtrcShimToolkit* toolkit) { atomic_store(&chosenToolkit, toolkit); }
static inline const char* dispatchName(const BtrcShimToolkit* toolkit) { return toolkit->name; }
static inline const BtrcShimWebFamily* dispatchWeb(const BtrcShimToolkit* toolkit) { return toolkit->web; }
static inline unsigned int dispatchVersion(const BtrcShimToolkit* toolkit) { return toolkit->abiVersion; }
static inline unsigned int dispatchAbi(void) { return BTRC_SHIM_TOOLKIT_ABI; }
static inline unsigned int dispatchSize(const BtrcShimToolkit* toolkit) { return toolkit->size; }
static inline unsigned int dispatchMinimumSize(void) { return BTRC_SHIM_TOOLKIT_FIRST_SIZE; }
static bool dispatchProbe(const BtrcShimToolkit* toolkit, char* reason, unsigned int length) {
	return toolkit->probe == NULL || toolkit->probe(reason, length);
}

static bool executableDirectory(char* directory, size_t size);
static const BtrcShimToolkit* dispatchLoad(const char* path, bool* tried);
static const BtrcShimToolkit* dispatchAdopt(const BtrcShimToolkit* toolkit);
static const char* dispatchFamilyName(int index);
static bool dispatchPresent(const BtrcShimToolkit* toolkit, int index);
static size_t dispatchFamilySize(const BtrcShimToolkit* toolkit, int index, size_t* required);
static const char* dispatchMissing(const BtrcShimToolkit* toolkit, int index);

#if defined(_WIN32)
#define dispatchWindows() true
#else
#define dispatchWindows() false
#endif
#define dispatchFormat snprintf
#include "ShimDispatchPolicy.generated.h"
#undef dispatchFormat
#undef dispatchWindows

/* One typed mapping for family queries and validation. ShimToolkit.h
 * supplies the exact member signatures and declaration order. */
#define SHIM_FAMILIES(X) \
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
	X(TOOLBAR_SEARCH, ToolbarSearch, toolbarSearch, "toolbarSearch") \
	X(TOOLBAR_FOCUS, ToolbarFocus, toolbarFocus, "toolbarFocus") \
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
	X(SEGMENTED, Segmented, segmented, "segmented")

#define FAMILY_NAME(key, Type, field, label) [DISPATCH_##key] = label,
static const char* dispatchFamilyName(int index) {
	static const char* const names[] = { SHIM_FAMILIES(FAMILY_NAME) };
	_Static_assert(sizeof names / sizeof names[0] == DISPATCH_COUNT, "toolkit families");
	return names[index];
}
#undef FAMILY_NAME

#define FAMILY_PRESENT(key, Type, field, label) case DISPATCH_##key: return toolkit->field != NULL;
static bool dispatchPresent(const BtrcShimToolkit* toolkit, int index) {
	switch (index) {
		SHIM_FAMILIES(FAMILY_PRESENT)
		default: return false;
	}
}
#undef FAMILY_PRESENT

#define FAMILY_SIZE(key, Type, field, label) \
	case DISPATCH_##key: *required = sizeof(BtrcShim##Type##Family); return toolkit->field->size;
static size_t dispatchFamilySize(const BtrcShimToolkit* toolkit, int index, size_t* required) {
	switch (index) {
		SHIM_FAMILIES(FAMILY_SIZE)
		default: return 0;
	}
}
#undef FAMILY_SIZE

#define MISSING_MEMBER(type, function, member, parameters, arguments) if (family->member == NULL) { return #member; }
#define MISSING_VOID(function, member, parameters, arguments) if (family->member == NULL) { return #member; }
#define FAMILY_MISSING(key, Type, field, label) \
	case DISPATCH_##key: { \
		const BtrcShim##Type##Family* family = toolkit->field; \
		BTRC_SHIM_##key(MISSING_MEMBER, MISSING_VOID) \
		return NULL; \
	}
static const char* dispatchMissing(const BtrcShimToolkit* toolkit, int index) {
	switch (index) {
		SHIM_FAMILIES(FAMILY_MISSING)
		default: return NULL;
	}
}
#undef FAMILY_MISSING
#undef MISSING_VOID
#undef MISSING_MEMBER

#if defined(_WIN32)

static bool executableDirectory(char* directory, size_t size) {
	wchar_t wide[MAX_PATH];
	DWORD length = GetModuleFileNameW(NULL, wide, MAX_PATH);
	if (length == 0 || length >= MAX_PATH) { return false; }
	while (length > 0 && wide[length - 1] != L'\\' && wide[length - 1] != L'/') { length--; }
	if (length == 0) { return false; }
	wide[length - 1] = L'\0';
	return WideCharToMultiByte(CP_UTF8, 0, wide, -1, directory, (int)size, NULL, NULL) > 0;
}

/* The entry of the module at `path`, or null with the reason recorded. */
static BtrcShimToolkitEntryFn openModule(const char* path) {
	wchar_t wide[MAX_PATH];
	if (MultiByteToWideChar(CP_UTF8, 0, path, -1, wide, MAX_PATH) <= 0) { (void)dispatchFail("cannot convert the path %s%s", path, ""); return NULL; }
	if (GetFileAttributesW(wide) == INVALID_FILE_ATTRIBUTES) { return NULL; }
	HMODULE module = LoadLibraryExW(wide, NULL, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
	if (module == NULL) {
		char code[32];
		snprintf(code, sizeof code, "%lu", (unsigned long)GetLastError());
		(void)dispatchFail("cannot load %s: error %s", path, code);
		return NULL;
	}
	FARPROC entry = GetProcAddress(module, "btrcShimToolkitEntry");
	if (entry == NULL) {
		FreeLibrary(module);
		(void)dispatchFail("%s does not export btrcShimToolkitEntry%s", path, "");
		return NULL;
	}
	BtrcShimToolkitEntryFn function;
	memcpy(&function, &entry, sizeof function);
	return function;
}
#else

static bool executableDirectory(char* directory, size_t size) {
	ssize_t length = readlink("/proc/self/exe", directory, size - 1);
	if (length <= 0 || (size_t)length >= size - 1) { return false; }
	directory[length] = '\0';
	char* slash = strrchr(directory, '/');
	if (slash == NULL || slash == directory) { return false; }
	*slash = '\0';
	return true;
}

static BtrcShimToolkitEntryFn openModule(const char* path) {
	if (access(path, F_OK) != 0) { return NULL; }
	void* module = dlopen(path, RTLD_NOW | RTLD_LOCAL);
	if (module == NULL) {
		const char* reason = dlerror();
		(void)dispatchFail("cannot load %s: %s", path, reason == NULL ? "unknown error" : reason);
		return NULL;
	}
	void* entry = dlsym(module, "btrcShimToolkitEntry");
	if (entry == NULL) {
		dlclose(module);
		(void)dispatchFail("%s does not export btrcShimToolkitEntry%s", path, "");
		return NULL;
	}
	BtrcShimToolkitEntryFn function;
	memcpy(&function, &entry, sizeof function);
	return function;
}
#endif

static const BtrcShimToolkit* dispatchLoad(const char* path, bool* tried) {
	BtrcShimToolkitEntryFn entry = openModule(path);
	*tried = entry != NULL || lastError[0] != '\0';
	if (entry == NULL) { return NULL; }
	const BtrcShimToolkit* toolkit = entry(BTRC_SHIM_TOOLKIT_ABI);
	if (toolkit == NULL) {
		dispatchFail("%s cannot serve this program's ABI%s", path, "");
		return NULL;
	}
	if (toolkit->size >= offsetof(BtrcShimToolkit, connect) + sizeof toolkit->connect && toolkit->connect != NULL) {
		toolkit->connect(&btrcShimHostServices);
	}
	return toolkit;
}

/* A short ABI 1 table has no trailing families. Copy only complete
 * fields, even when the reported size ends partway through a pointer. */
#define FAMILY_COPY(key, Type, field, label) \
	if (toolkit->size >= offsetof(BtrcShimToolkit, field) + sizeof toolkit->field) { adopted.field = toolkit->field; }
static const BtrcShimToolkit* dispatchAdopt(const BtrcShimToolkit* toolkit) {
	static BtrcShimToolkit adopted;
	adopted = (BtrcShimToolkit){
		.size = (unsigned int)sizeof adopted,
		.abiVersion = toolkit->abiVersion,
		.name = toolkit->name,
		.probe = toolkit->probe,
	};
	SHIM_FAMILIES(FAMILY_COPY)
	return &adopted;
}
#undef FAMILY_COPY
#undef SHIM_FAMILIES

const BtrcShimWebFamily* btrcShimSelectedWeb(const BtrcShimWebFamily* builtin) {
	return dispatchSelectedWeb(builtin);
}

/* The required families forward every function. btrcShimInit's forwarder
 * is generated under another name, because initializing also fixes the
 * choice: the linked-in toolkit when nothing was chosen before it. */
bool btrcShimForwardInit(void);
#define btrcShimInit btrcShimForwardInit
#define BTRC_SHIM_FORWARD_CORE(type, function, member, parameters, arguments) \
	type function parameters { return dispatchActive()->core->member arguments; }
#define BTRC_SHIM_FORWARD_CORE_VOID(function, member, parameters, arguments) \
	void function parameters { dispatchActive()->core->member arguments; }
BTRC_SHIM_CORE(BTRC_SHIM_FORWARD_CORE, BTRC_SHIM_FORWARD_CORE_VOID)
#undef btrcShimInit

bool btrcShimInit(void) {
	const BtrcShimToolkit* expected = NULL;
	atomic_compare_exchange_strong(&chosenToolkit, &expected, &btrcShimBuiltinToolkit);
	return btrcShimForwardInit();
}

#define BTRC_SHIM_FORWARD_CONTROLS(type, function, member, parameters, arguments) \
	type function parameters { return dispatchActive()->controls->member arguments; }
#define BTRC_SHIM_FORWARD_CONTROLS_VOID(function, member, parameters, arguments) \
	void function parameters { dispatchActive()->controls->member arguments; }
BTRC_SHIM_CONTROLS(BTRC_SHIM_FORWARD_CONTROLS, BTRC_SHIM_FORWARD_CONTROLS_VOID)

#define BTRC_SHIM_FORWARD_SURFACE(type, function, member, parameters, arguments) \
	type function parameters { return dispatchActive()->surface->member arguments; }
#define BTRC_SHIM_FORWARD_SURFACE_VOID(function, member, parameters, arguments) \
	void function parameters { dispatchActive()->surface->member arguments; }
BTRC_SHIM_SURFACE(BTRC_SHIM_FORWARD_SURFACE, BTRC_SHIM_FORWARD_SURFACE_VOID)

/* The optional families: without one, creators answer null, queries
 * answer false or zero, and a limitation says what is missing. */
bool btrcShimWindowShowColor(BtrcShimWindow* window, int width, int height, int red, int green, int blue, int alpha) {
	const BtrcShimColorFamily* family = dispatchActive()->color;
	return family != NULL && family->windowShowColor(window, width, height, red, green, blue, alpha);
}

BtrcShimControl* btrcShimCanvasCreate(unsigned int id) {
	const BtrcShimCanvasFamily* family = dispatchActive()->canvas;
	return family == NULL ? NULL : family->canvasCreate(id);
}
void btrcShimCanvasBegin(BtrcShimControl* canvas) {
	const BtrcShimCanvasFamily* family = dispatchActive()->canvas;
	if (family != NULL) { family->canvasBegin(canvas); }
}
void btrcShimCanvasNumber(BtrcShimControl* canvas, double value) {
	const BtrcShimCanvasFamily* family = dispatchActive()->canvas;
	if (family != NULL) { family->canvasNumber(canvas, value); }
}
void btrcShimCanvasImage(BtrcShimControl* canvas, const unsigned char* rgba, int width, int height) {
	const BtrcShimCanvasFamily* family = dispatchActive()->canvas;
	if (family != NULL) { family->canvasImage(canvas, rgba, width, height); }
}
bool btrcShimCanvasEnd(BtrcShimControl* canvas) {
	const BtrcShimCanvasFamily* family = dispatchActive()->canvas;
	return family != NULL && family->canvasEnd(canvas);
}

const char* btrcShimMaterialLimitation(void) {
	const BtrcShimMaterialFamily* family = dispatchActive()->material;
	if (family != NULL) { return family->materialLimitation(); }
	static char text[160];
	return dispatchLimitation(text, sizeof text, "material views");
}
BtrcShimControl* btrcShimMaterialCreate(unsigned int id, int kind) {
	const BtrcShimMaterialFamily* family = dispatchActive()->material;
	return family == NULL ? NULL : family->materialCreate(id, kind);
}
bool btrcShimMaterialIsGlass(BtrcShimControl* material) {
	const BtrcShimMaterialFamily* family = dispatchActive()->material;
	return family != NULL && family->materialIsGlass(material);
}
bool btrcShimMaterialSetTint(BtrcShimControl* material, double red, double green, double blue, double alpha) {
	const BtrcShimMaterialFamily* family = dispatchActive()->material;
	return family != NULL && family->materialSetTint(material, red, green, blue, alpha);
}
void btrcShimMaterialSetCornerRadius(BtrcShimControl* material, double radius) {
	const BtrcShimMaterialFamily* family = dispatchActive()->material;
	if (family != NULL) { family->materialSetCornerRadius(material, radius); }
}

const char* btrcShimFrameTransport(void) {
	const BtrcShimSharedFrameFamily* family = dispatchActive()->sharedFrame;
	return family == NULL ? "" : family->frameTransport();
}
BtrcShimControl* btrcShimFrameCreate(unsigned int id) {
	const BtrcShimSharedFrameFamily* family = dispatchActive()->sharedFrame;
	return family == NULL ? NULL : family->frameCreate(id);
}
const char* btrcShimFrameListen(BtrcShimControl* control, int producerPid) {
	const BtrcShimSharedFrameFamily* family = dispatchActive()->sharedFrame;
	return family == NULL ? NULL : family->frameListen(control, producerPid);
}
void btrcShimFrameDisconnect(BtrcShimControl* control) {
	const BtrcShimSharedFrameFamily* family = dispatchActive()->sharedFrame;
	if (family != NULL) { family->frameDisconnect(control); }
}
bool btrcShimFramePresent(BtrcShimControl* control) {
	const BtrcShimSharedFrameFamily* family = dispatchActive()->sharedFrame;
	return family != NULL && family->framePresent(control);
}
void btrcShimFrameAnnounce(BtrcShimControl* control, bool announcing, unsigned int window) {
	const BtrcShimSharedFrameFamily* family = dispatchActive()->sharedFrame;
	if (family != NULL) { family->frameAnnounce(control, announcing, window); }
}
bool btrcShimFrameTakeAnnouncement(BtrcShimControl* control) {
	const BtrcShimSharedFrameFamily* family = dispatchActive()->sharedFrame;
	return family != NULL && family->frameTakeAnnouncement(control);
}
int btrcShimFrameWidth(BtrcShimControl* control) {
	const BtrcShimSharedFrameFamily* family = dispatchActive()->sharedFrame;
	return family == NULL ? 0 : family->frameWidth(control);
}
int btrcShimFrameHeight(BtrcShimControl* control) {
	const BtrcShimSharedFrameFamily* family = dispatchActive()->sharedFrame;
	return family == NULL ? 0 : family->frameHeight(control);
}

/* Without accessibility, drawn views publish nothing, the readers find no
 * exposed element, and the input-method drivers refuse. */
#define USE_ACCESSIBILITY const BtrcShimAccessibilityFamily* family = dispatchActive()->accessibility
void btrcShimAccessibilityBegin(BtrcShimWindow* window, unsigned int view, float x, float y, float width, float height) {
	USE_ACCESSIBILITY;
	if (family != NULL) { family->accessibilityBegin(window, view, x, y, width, height); }
}
void btrcShimAccessibilityAdd(BtrcShimWindow* window, unsigned int view, long long key, long long parent, int role, const char* label, const char* value, const char* hint, float x, float y, float width, float height, unsigned int state, double minimum, double maximum, double current) {
	USE_ACCESSIBILITY;
	if (family != NULL) { family->accessibilityAdd(window, view, key, parent, role, label, value, hint, x, y, width, height, state, minimum, maximum, current); }
}
bool btrcShimAccessibilityCommit(BtrcShimWindow* window, unsigned int view) {
	USE_ACCESSIBILITY;
	return family != NULL && family->accessibilityCommit(window, view);
}
void btrcShimAccessibilityAnnounce(BtrcShimWindow* window, const char* text, bool assertive) {
	USE_ACCESSIBILITY;
	if (family != NULL) { family->accessibilityAnnounce(window, text, assertive); }
}
void btrcShimAccessibilityRemove(BtrcShimWindow* window, unsigned int view) {
	USE_ACCESSIBILITY;
	if (family != NULL) { family->accessibilityRemove(window, view); }
}
const char* btrcShimAccessibilityPlatformName(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? "none" : family->accessibilityPlatformName();
}
int btrcShimAccessibilityExposedCount(BtrcShimWindow* window, unsigned int view) {
	USE_ACCESSIBILITY;
	return family == NULL ? 0 : family->accessibilityExposedCount(window, view);
}
bool btrcShimAccessibilityRead(BtrcShimWindow* window, unsigned int view, int index) {
	USE_ACCESSIBILITY;
	return family != NULL && family->accessibilityRead(window, view, index);
}
const char* btrcShimAccessibilityReadRole(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? "" : family->accessibilityReadRole();
}
const char* btrcShimAccessibilityReadSubrole(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? "" : family->accessibilityReadSubrole();
}
const char* btrcShimAccessibilityReadLabel(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? "" : family->accessibilityReadLabel();
}
const char* btrcShimAccessibilityReadValue(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? "" : family->accessibilityReadValue();
}
int btrcShimAccessibilityReadDepth(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? 0 : family->accessibilityReadDepth();
}
bool btrcShimAccessibilityReadEnabled(void) {
	USE_ACCESSIBILITY;
	return family != NULL && family->accessibilityReadEnabled();
}
bool btrcShimAccessibilityReadFocused(void) {
	USE_ACCESSIBILITY;
	return family != NULL && family->accessibilityReadFocused();
}
double btrcShimAccessibilityReadX(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? 0.0 : family->accessibilityReadX();
}
double btrcShimAccessibilityReadY(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? 0.0 : family->accessibilityReadY();
}
double btrcShimAccessibilityReadWidth(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? 0.0 : family->accessibilityReadWidth();
}
double btrcShimAccessibilityReadHeight(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? 0.0 : family->accessibilityReadHeight();
}
bool btrcShimAccessibilityPerform(BtrcShimWindow* window, unsigned int view, int index, int action) {
	USE_ACCESSIBILITY;
	return family != NULL && family->accessibilityPerform(window, view, index, action);
}
long long btrcShimAccessibilityKeyAt(BtrcShimWindow* window, unsigned int view, double x, double y) {
	USE_ACCESSIBILITY;
	return family == NULL ? -1LL : family->accessibilityKeyAt(window, view, x, y);
}
bool btrcShimWindowDeliverText(BtrcShimWindow* window, const char* text) {
	USE_ACCESSIBILITY;
	return family != NULL && family->windowDeliverText(window, text);
}
bool btrcShimWindowDeliverComposition(BtrcShimWindow* window, const char* text, int start, int length) {
	USE_ACCESSIBILITY;
	return family != NULL && family->windowDeliverComposition(window, text, start, length);
}
bool btrcShimWindowDeliverCommand(BtrcShimWindow* window, const char* name) {
	USE_ACCESSIBILITY;
	return family != NULL && family->windowDeliverCommand(window, name);
}
bool btrcShimWindowDeliverKey(BtrcShimWindow* window, const char* characters, int keyCode) {
	USE_ACCESSIBILITY;
	return family != NULL && family->windowDeliverKey(window, characters, keyCode);
}
double btrcShimWindowTextInputCaret(BtrcShimWindow* window, int component) {
	USE_ACCESSIBILITY;
	return family == NULL ? 0.0 : family->windowTextInputCaret(window, component);
}
const char* btrcShimTextInputPlatformName(void) {
	USE_ACCESSIBILITY;
	return family == NULL ? "none" : family->textInputPlatformName();
}
#undef USE_ACCESSIBILITY

/* External controls (ShimExternal.h). */
static const BtrcShimExternalFamily* externalFamily(void) { return dispatchActive()->external; }

BtrcShimControl* btrcShimExternalCreate(unsigned int id, void* state, const BtrcShimExternalMethods* methods) {
	const BtrcShimExternalFamily* family = externalFamily();
	return family == NULL ? NULL : family->externalCreate(id, state, methods);
}
void* btrcShimExternalState(BtrcShimControl* control) {
	const BtrcShimExternalFamily* family = externalFamily();
	return family == NULL ? NULL : family->externalState(control);
}
void btrcShimExternalMarkDirty(BtrcShimControl* control) {
	const BtrcShimExternalFamily* family = externalFamily();
	if (family != NULL) { family->externalMarkDirty(control); }
}
void btrcShimExternalPushText(BtrcShimControl* control, unsigned int type, int data, const char* text) {
	const BtrcShimExternalFamily* family = externalFamily();
	if (family != NULL) { family->externalPushText(control, type, data, text); }
}
void btrcShimExternalRegisterPoller(int (*poll)(void* context), void* context) {
	const BtrcShimExternalFamily* family = externalFamily();
	if (family != NULL) { family->externalRegisterPoller(poll, context); }
}
bool btrcShimExternalAdoptWidget(BtrcShimControl* control, void* widget) {
	const BtrcShimExternalFamily* family = externalFamily();
	return family != NULL && family->externalAdoptWidget(control, widget);
}

/* The desktop portal's parent window (ShimPortal.h). */
static const BtrcShimPortalFamily* portalFamily(void) { return dispatchActive()->portal; }

BtrcShimWindowExport* btrcShimPortalExport(BtrcShimWindow* window) {
	const BtrcShimPortalFamily* family = portalFamily();
	return family == NULL ? NULL : family->portalExport(window);
}
const char* btrcShimPortalIdentifier(BtrcShimWindowExport* exported) {
	const BtrcShimPortalFamily* family = portalFamily();
	return family == NULL ? NULL : family->portalIdentifier(exported);
}
void btrcShimPortalRelease(BtrcShimWindowExport* exported) {
	const BtrcShimPortalFamily* family = portalFamily();
	if (family != NULL) { family->portalRelease(exported); }
}

/* The store's publishing hooks (ShimAccessibility.c calls them by these
 * names): without the family, nothing is published or exposed and no
 * action is pushed. */
#define USE_HOOKS const BtrcShimAccessibilityHooksFamily* family = dispatchActive()->accessibilityHooks
void btrcShimAccessibilityPublished(BtrcShimWindow* window, BtrcShimAccessibleView* view, bool removed) {
	USE_HOOKS;
	if (family != NULL) { family->accessibilityPublished(window, view, removed); }
}
void btrcShimAccessibilitySpeak(BtrcShimWindow* window, const char* text, bool assertive) {
	USE_HOOKS;
	if (family != NULL) { family->accessibilitySpeak(window, text, assertive); }
}
bool btrcShimAccessibilityPushAction(BtrcShimWindow* window, unsigned int view, long long key, int action) {
	USE_HOOKS;
	return family != NULL && family->accessibilityPushAction(window, view, key, action);
}
int btrcShimAccessibilityPlatformCount(BtrcShimWindow* window, BtrcShimAccessibleView* view) {
	USE_HOOKS;
	return family == NULL ? 0 : family->accessibilityPlatformCount(window, view);
}
bool btrcShimAccessibilityPlatformRead(BtrcShimWindow* window, BtrcShimAccessibleView* view, int index, BtrcShimExposed* out) {
	USE_HOOKS;
	return family != NULL && family->accessibilityPlatformRead(window, view, index, out);
}
bool btrcShimAccessibilityPlatformPerform(BtrcShimWindow* window, BtrcShimAccessibleView* view, int index, int action) {
	USE_HOOKS;
	return family != NULL && family->accessibilityPlatformPerform(window, view, index, action);
}
long long btrcShimAccessibilityPlatformKeyAt(BtrcShimWindow* window, BtrcShimAccessibleView* view, double x, double y) {
	USE_HOOKS;
	return family == NULL ? -1LL : family->accessibilityPlatformKeyAt(window, view, x, y);
}
#undef USE_HOOKS

/* The composite view families and the list (ShimViews.h): without one, its
 * creators answer null, its queries zero or false, and its setters do
 * nothing. */
#define BTRC_SHIM_OPTIONAL(Type, field, type, function, member, parameters, arguments) \
	type function parameters { \
		const BtrcShim##Type##Family* present = dispatchActive()->field; \
		return present == NULL ? (type)0 : present->member arguments; \
	}
#define BTRC_SHIM_OPTIONAL_VOID(Type, field, function, member, parameters, arguments) \
	void function parameters { \
		const BtrcShim##Type##Family* present = dispatchActive()->field; \
		if (present != NULL) { present->member arguments; } \
	}
#define BTRC_SHIM_FORWARD_HOST(type, function, member, parameters, arguments) BTRC_SHIM_OPTIONAL(Host, host, type, function, member, parameters, arguments)
#define BTRC_SHIM_FORWARD_HOST_VOID(function, member, parameters, arguments) BTRC_SHIM_OPTIONAL_VOID(Host, host, function, member, parameters, arguments)
BTRC_SHIM_HOST(BTRC_SHIM_FORWARD_HOST, BTRC_SHIM_FORWARD_HOST_VOID)
#define BTRC_SHIM_FORWARD_TOOLBAR(type, function, member, parameters, arguments) BTRC_SHIM_OPTIONAL(Toolbar, toolbar, type, function, member, parameters, arguments)
#define BTRC_SHIM_FORWARD_TOOLBAR_VOID(function, member, parameters, arguments) BTRC_SHIM_OPTIONAL_VOID(Toolbar, toolbar, function, member, parameters, arguments)
BTRC_SHIM_TOOLBAR(BTRC_SHIM_FORWARD_TOOLBAR, BTRC_SHIM_FORWARD_TOOLBAR_VOID)
void btrcShimToolbarFocusSearch(BtrcShimControl* toolbar, int item) {
	const BtrcShimToolbarFocusFamily* family = dispatchActive()->toolbarFocus;
	if (family != NULL) { family->toolbarFocusSearch(toolbar, item); }
}

void btrcShimToolbarSetSearchText(BtrcShimControl* toolbar, int item, const char* text) {
	const BtrcShimToolbarSearchFamily* family = dispatchActive()->toolbarSearch;
	if (family != NULL) { family->toolbarSetSearchText(toolbar, item, text); }
}
#define BTRC_SHIM_FORWARD_SPLIT(type, function, member, parameters, arguments) BTRC_SHIM_OPTIONAL(Split, split, type, function, member, parameters, arguments)
#define BTRC_SHIM_FORWARD_SPLIT_VOID(function, member, parameters, arguments) BTRC_SHIM_OPTIONAL_VOID(Split, split, function, member, parameters, arguments)
BTRC_SHIM_SPLIT(BTRC_SHIM_FORWARD_SPLIT, BTRC_SHIM_FORWARD_SPLIT_VOID)
#define BTRC_SHIM_FORWARD_TABLE(type, function, member, parameters, arguments) BTRC_SHIM_OPTIONAL(Table, table, type, function, member, parameters, arguments)
#define BTRC_SHIM_FORWARD_TABLE_VOID(function, member, parameters, arguments) BTRC_SHIM_OPTIONAL_VOID(Table, table, function, member, parameters, arguments)
BTRC_SHIM_TABLE(BTRC_SHIM_FORWARD_TABLE, BTRC_SHIM_FORWARD_TABLE_VOID)
#define BTRC_SHIM_FORWARD_POPOVER(type, function, member, parameters, arguments) BTRC_SHIM_OPTIONAL(Popover, popover, type, function, member, parameters, arguments)
#define BTRC_SHIM_FORWARD_POPOVER_VOID(function, member, parameters, arguments) BTRC_SHIM_OPTIONAL_VOID(Popover, popover, function, member, parameters, arguments)
BTRC_SHIM_POPOVER(BTRC_SHIM_FORWARD_POPOVER, BTRC_SHIM_FORWARD_POPOVER_VOID)
#define BTRC_SHIM_FORWARD_DIALOG(type, function, member, parameters, arguments) BTRC_SHIM_OPTIONAL(Dialog, dialog, type, function, member, parameters, arguments)
#define BTRC_SHIM_FORWARD_DIALOG_VOID(function, member, parameters, arguments) BTRC_SHIM_OPTIONAL_VOID(Dialog, dialog, function, member, parameters, arguments)
BTRC_SHIM_DIALOG(BTRC_SHIM_FORWARD_DIALOG, BTRC_SHIM_FORWARD_DIALOG_VOID)
#define BTRC_SHIM_FORWARD_TABS(type, function, member, parameters, arguments) BTRC_SHIM_OPTIONAL(Tabs, tabs, type, function, member, parameters, arguments)
#define BTRC_SHIM_FORWARD_TABS_VOID(function, member, parameters, arguments) BTRC_SHIM_OPTIONAL_VOID(Tabs, tabs, function, member, parameters, arguments)
BTRC_SHIM_TABS(BTRC_SHIM_FORWARD_TABS, BTRC_SHIM_FORWARD_TABS_VOID)
#define BTRC_SHIM_FORWARD_LIST(type, function, member, parameters, arguments) BTRC_SHIM_OPTIONAL(List, list, type, function, member, parameters, arguments)
#define BTRC_SHIM_FORWARD_LIST_VOID(function, member, parameters, arguments) BTRC_SHIM_OPTIONAL_VOID(List, list, function, member, parameters, arguments)
BTRC_SHIM_LIST(BTRC_SHIM_FORWARD_LIST, BTRC_SHIM_FORWARD_LIST_VOID)

/* Per-view native GPU surfaces (ShimSurface.h): optional, absent falls back
 * to offscreen compositing inside ShimGPUView. */
BtrcShimChildSurface* btrcShimChildSurfaceCreate(BtrcShimWindow* window) {
	const BtrcShimChildSurfaceFamily* family = dispatchActive()->childSurface;
	return family == NULL ? NULL : family->childSurfaceCreate(window);
}
bool btrcShimChildSurfaceSource(BtrcShimChildSurface* surface, BtrcGpuSurfaceSource* source) {
	const BtrcShimChildSurfaceFamily* family = dispatchActive()->childSurface;
	return family != NULL && family->childSurfaceSource(surface, source);
}
void btrcShimChildSurfacePlace(BtrcShimChildSurface* surface, double x, double y, double width, double height, bool visible) {
	const BtrcShimChildSurfaceFamily* family = dispatchActive()->childSurface;
	if (family != NULL) { family->childSurfacePlace(surface, x, y, width, height, visible); }
}
void btrcShimChildSurfaceDestroy(BtrcShimChildSurface* surface) {
	const BtrcShimChildSurfaceFamily* family = dispatchActive()->childSurface;
	if (family != NULL) { family->childSurfaceDestroy(surface); }
}

/* Native two-state switch (ShimControls.h): optional, absent falls back to a
 * checkable button in ShimSwitch. */
BtrcShimControl* btrcShimSwitchCreate(unsigned int id, bool on) {
	const BtrcShimSwitchFamily* family = dispatchActive()->switches;
	return family == NULL ? NULL : family->switchCreate(id, on);
}
void btrcShimSwitchSet(BtrcShimControl* control, bool on) {
	const BtrcShimSwitchFamily* family = dispatchActive()->switches;
	if (family != NULL) { family->switchSet(control, on); }
}

/* Optional normalized sub-rectangle crop on a picture (ShimControls.h). */
void btrcShimPictureSetSourceRect(BtrcShimControl* picture, bool active, double x, double y, double width, double height) {
	const BtrcShimPictureCropFamily* family = dispatchActive()->pictureCrop;
	if (family != NULL) { family->pictureSetSourceRect(picture, active, x, y, width, height); }
}

/* Optional native single-selection segmented control (ShimControls.h). */
BtrcShimControl* btrcShimSegmentedCreate(unsigned int id) {
	const BtrcShimSegmentedFamily* family = dispatchActive()->segmented;
	return family == NULL ? NULL : family->segmentedCreate(id);
}
void btrcShimSegmentedClear(BtrcShimControl* control) {
	const BtrcShimSegmentedFamily* family = dispatchActive()->segmented;
	if (family != NULL) { family->segmentedClear(control); }
}
void btrcShimSegmentedAppend(BtrcShimControl* control, const char* label, const char* symbol, bool enabled) {
	const BtrcShimSegmentedFamily* family = dispatchActive()->segmented;
	if (family != NULL) { family->segmentedAppend(control, label, symbol, enabled); }
}
void btrcShimSegmentedSetSelected(BtrcShimControl* control, int index) {
	const BtrcShimSegmentedFamily* family = dispatchActive()->segmented;
	if (family != NULL) { family->segmentedSetSelected(control, index); }
}
void btrcShimSegmentedSetSegmentIcon(BtrcShimControl* control, int index, const char* symbol) {
	const BtrcShimSegmentedFamily* family = dispatchActive()->segmented;
	if (family != NULL) { family->segmentedSetSegmentIcon(control, index, symbol); }
}
void btrcShimSegmentedSetSegmentEnabled(BtrcShimControl* control, int index, bool enabled) {
	const BtrcShimSegmentedFamily* family = dispatchActive()->segmented;
	if (family != NULL) { family->segmentedSetSegmentEnabled(control, index, enabled); }
}

bool btrcShimWindowSetBackdrop(BtrcShimWindow* window, int kind) {
	const BtrcShimBackdropFamily* family = dispatchActive()->backdrop;
	return family != NULL && family->windowSetBackdrop(window, kind);
}
const char* btrcShimBackdropLimitation(void) {
	const BtrcShimBackdropFamily* family = dispatchActive()->backdrop;
	if (family != NULL) { return family->backdropLimitation(); }
	static char text[160];
	return dispatchLimitation(text, sizeof text, "window backdrops");
}
