/* btrc-native-justification: abi — implements part of the shim's C contract for a platform's toolkit table. */
/* The composite view families (ShimViews.h) on a single-toolkit platform
 * whose toolkit does not have them yet: every family is absent, as the
 * dispatcher answers for a table without it. Creators answer null, queries
 * zero or false, setters do nothing, and btrcShimToolkitHas (in
 * ShimSingleToolkit.c) does not name them, so the BTRC views report that
 * they are unavailable. A toolkit that implements a family drops this file
 * from its platform in btrc.toml. */
#include "ShimToolkit.h"
#include <stdio.h>

#if defined(__ANDROID__)
#define BTRC_SHIM_ABSENT_TOOLKIT "android"
#else
#define BTRC_SHIM_ABSENT_TOOLKIT "uikit"
#endif

/* The generated definitions name every parameter of the contract and use
 * none of them. */
#if defined(__clang__) || defined(__GNUC__)
#pragma GCC diagnostic ignored "-Wunused-parameter"
#endif

#define BTRC_SHIM_ABSENT(type, function, member, parameters, arguments) \
	type function parameters { return (type)0; }
#define BTRC_SHIM_ABSENT_VOID(function, member, parameters, arguments) \
	void function parameters {}

BTRC_SHIM_HOST(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)
BTRC_SHIM_TOOLBAR(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)
BTRC_SHIM_TOOLBAR_SEARCH(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)
BTRC_SHIM_TOOLBAR_FOCUS(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)
BTRC_SHIM_SPLIT(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)
BTRC_SHIM_TABLE(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)
BTRC_SHIM_POPOVER(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)
BTRC_SHIM_DIALOG(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)
BTRC_SHIM_TABS(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)

bool btrcShimWindowSetBackdrop(BtrcShimWindow* window, int kind) { return false; }

const char* btrcShimBackdropLimitation(void) { return "the " BTRC_SHIM_ABSENT_TOOLKIT " toolkit has no window backdrops"; }
