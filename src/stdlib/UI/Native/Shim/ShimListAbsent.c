/* btrc-native-justification: abi — implements part of the shim's C contract for a platform's toolkit table. */
/* The list family (ShimViews.h) on a single-toolkit platform whose toolkit
 * does not have it yet, Android: it is absent, as the dispatcher answers for
 * a table without it. The creator answers null, the queries zero, the
 * setters do nothing, and btrcShimToolkitHas (ShimSingleToolkit.c) does not
 * name it, so RecycledViewList uses the first-party ring. A toolkit that
 * implements the family drops this file from its platform in btrc.toml. */
#include "ShimToolkit.h"

/* The definitions name every parameter of the contract and use none. */
#if defined(__clang__) || defined(__GNUC__)
#pragma GCC diagnostic ignored "-Wunused-parameter"
#endif

#define BTRC_SHIM_ABSENT(type, function, member, parameters, arguments) \
	type function parameters { return (type)0; }
#define BTRC_SHIM_ABSENT_VOID(function, member, parameters, arguments) \
	void function parameters {}

BTRC_SHIM_LIST(BTRC_SHIM_ABSENT, BTRC_SHIM_ABSENT_VOID)
