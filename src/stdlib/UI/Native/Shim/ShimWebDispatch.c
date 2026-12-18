/* btrc-native-justification: abi — forwards each shim call through the function table of the toolkit loaded at run time. */
/* Windows links this file and its built-in web engine only for Shim.ShimWeb.
 * A module supplies its own web engine through the optional toolkit family. */
#include "ShimToolkit.h"

#define BTRC_SHIM_FORWARD_WEB(type, function, member, parameters, arguments) \
	type function parameters { \
		const BtrcShimWebFamily* family = btrcShimSelectedWeb(&btrcShimBuiltinWeb); \
		return family == NULL ? NULL : family->member arguments; \
	}
#define BTRC_SHIM_FORWARD_WEB_VOID(function, member, parameters, arguments) \
	void function parameters { \
		const BtrcShimWebFamily* family = btrcShimSelectedWeb(&btrcShimBuiltinWeb); \
		if (family != NULL) { family->member arguments; } \
	}
BTRC_SHIM_WEB(BTRC_SHIM_FORWARD_WEB, BTRC_SHIM_FORWARD_WEB_VOID)
