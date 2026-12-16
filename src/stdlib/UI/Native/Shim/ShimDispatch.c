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
static inline unsigned int dispatchAbi(void) { return BTRC_SHIM_TOOLKIT_ABI; }
static inline unsigned int dispatchMinimumSize(void) { return BTRC_SHIM_TOOLKIT_FIRST_SIZE; }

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

const char* btrcShimMaterialLimitation(void) {
	const BtrcShimMaterialFamily* family = dispatchActive()->material;
	if (family != NULL) { return family->materialLimitation(); }
	static char text[160];
	return dispatchLimitation(text, sizeof text, "material views");
}

void btrcShimExternalRegisterPoller(int (*poll)(void* context), void* context) {
	const BtrcShimExternalFamily* family = dispatchActive()->external;
	if (family != NULL) { family->externalRegisterPoller(poll, context); }
}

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

const char* btrcShimBackdropLimitation(void) {
	const BtrcShimBackdropFamily* family = dispatchActive()->backdrop;
	if (family != NULL) { return family->backdropLimitation(); }
	static char text[160];
	return dispatchLimitation(text, sizeof text, "window backdrops");
}
