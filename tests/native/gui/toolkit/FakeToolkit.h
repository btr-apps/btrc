/* A toolkit table whose every function only counts its calls, for testing
 * the dispatcher (src/stdlib/UI/Native/Shim/ShimDispatch.c) without a window
 * system. Each file that includes it gets its own counter and records. */
#ifndef BTRC_FAKE_TOOLKIT_H
#define BTRC_FAKE_TOOLKIT_H
#include "Shim/ShimToolkit.h"

static int fakeCalls = 0;

#define FAKE_FUNCTION(type, function, member, parameters, arguments) \
	static type fake_##member parameters { fakeCalls++; return (type)0; }
#define FAKE_VOID_FUNCTION(function, member, parameters, arguments) \
	static void fake_##member parameters { fakeCalls++; }
#define FAKE_ENTRY(type, function, member, parameters, arguments) .member = fake_##member,
#define FAKE_VOID_ENTRY(function, member, parameters, arguments) .member = fake_##member,
#define FAKE_FAMILY(name, members) \
	BTRC_SHIM_##members(FAKE_FUNCTION, FAKE_VOID_FUNCTION) \
	static BtrcShim##name##Family fake##name = { \
		.size = sizeof(fake##name), BTRC_SHIM_##members(FAKE_ENTRY, FAKE_VOID_ENTRY) \
	}

FAKE_FAMILY(Core, CORE);
FAKE_FAMILY(Controls, CONTROLS);
FAKE_FAMILY(Surface, SURFACE);

#ifdef MODULE_VARIANT
FAKE_FAMILY(Material, MATERIAL);
FAKE_FAMILY(Accessibility, ACCESSIBILITY);
FAKE_FAMILY(External, EXTERNAL);
FAKE_FAMILY(Host, HOST);
FAKE_FAMILY(Toolbar, TOOLBAR);
FAKE_FAMILY(Split, SPLIT);
FAKE_FAMILY(Table, TABLE);
FAKE_FAMILY(Popover, POPOVER);
FAKE_FAMILY(Dialog, DIALOG);
FAKE_FAMILY(Tabs, TABS);
FAKE_FAMILY(Backdrop, BACKDROP);
FAKE_FAMILY(Web, WEB);
FAKE_FAMILY(List, LIST);
FAKE_FAMILY(ChildSurface, CHILD_SURFACE);
FAKE_FAMILY(Switch, SWITCH);
FAKE_FAMILY(PictureCrop, PICTURE_CROP);
FAKE_FAMILY(Segmented, SEGMENTED);
#else
FAKE_FAMILY(Canvas, CANVAS);
FAKE_FAMILY(SharedFrame, SHARED_FRAME);
FAKE_FAMILY(Portal, PORTAL);

const BtrcShimToolkit btrcShimBuiltinToolkit = {
	.size = sizeof(BtrcShimToolkit),
	.abiVersion = BTRC_SHIM_TOOLKIT_ABI,
	.name = "fake",
	.probe = NULL,
	.core = &fakeCore,
	.controls = &fakeControls,
	.surface = &fakeSurface,
	.canvas = &fakeCanvas,
	.material = NULL,
	.sharedFrame = &fakeSharedFrame,
	.accessibility = NULL,
	.external = NULL,
	.portal = &fakePortal,
};
#endif
#endif
