/* btrc-native-justification: abi — the shim's C contract, which every platform toolkit implements and the BTRC providers bind. */
#ifndef BTRC_SHIM_BUILTIN_NAMES_H
#define BTRC_SHIM_BUILTIN_NAMES_H
/* Included first by every source of a linked-in toolkit (Linux/Wayland,
 * Windows): its definitions of the shim's functions take these names, and
 * its table (Toolkit.c, Win32Toolkit.c) points at them, while ShimDispatch.c
 * defines the shim's own names. */
#define BTRC_SHIM_RENAME_BUILTINS
#include "ShimToolkitTypes.generated.h"
#undef BTRC_SHIM_RENAME_BUILTINS
#endif
