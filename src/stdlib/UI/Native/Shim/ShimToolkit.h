/* btrc-native-justification: abi — the shim's C contract, which every platform toolkit implements and the BTRC providers bind. */
#ifndef BTRC_SHIM_TOOLKIT_H
#define BTRC_SHIM_TOOLKIT_H
/* The provider table a shim toolkit implements (docs/design/native-and-themed-ui.md,
 * section 8). Linux and Windows can each run one of several toolkits, chosen
 * when the program starts; the dispatcher (ShimDispatch.c) defines every
 * btrcShim* function BTRC calls by forwarding to the chosen toolkit's table.
 *
 * A toolkit is either linked into the program (the first-party Wayland
 * provider on Linux, Win32 on Windows) or a toolkit module: a shared library,
 * libbtrc-toolkit-<name>.so or btrc-toolkit-<name>.dll, that exports
 *
 *     const BtrcShimToolkit* btrcShimToolkitEntry(unsigned int abiVersion);
 *
 * and returns null when it cannot serve that version.
 *
 * The contract of every function is the comment on its declaration in the
 * header each family names; this file only groups them. Every function runs
 * on the thread that called init, except pushWake. Strings passed in are
 * UTF-8 and borrowed for the call. A control's setter never queues an event;
 * only a person, or the automation functions, do.
 *
 * Families. A table points at one record per family; each record starts
 * with its size as the provider was built, then one function per member
 * in the order declared in ShimToolkitTypes.btrc. The required families must be present
 * with every member set. An optional family may be null, which makes what
 * it provides unavailable: its creators answer null and its queries answer
 * zero, false or an empty string, so the views built on it report that they
 * are not available (the design's Unavailable fallback). A present optional
 * family must set every member. Later versions only append families, never
 * members to a family, so a provider built against an older version keeps
 * working: its table ends before the families appended since, and the
 * dispatcher reads those as absent. A provider sets `size` to
 * sizeof(BtrcShimToolkit) as its header had it.
 *
 * The table grows only at its end. A toolkit built before a member was
 * appended has a shorter table; the dispatcher reads its size and treats
 * every member past it as an absent optional family. A family record grows
 * the same way, and a present family must be at least as long as this
 * program's record for it.
 * A module's table may also set `connect`, through which the program hands
 * it the services it offers modules (BtrcShimHostServices).
 *
 * Each list is an X-macro: F(return type, function, member, parameters,
 * arguments) for a function that returns a value and V(function, member,
 * parameters, arguments) for one that returns nothing. */
#include <stdbool.h>
#include <stddef.h>
#include "Shim.h"
#include "ShimControls.h"
#include "ShimSurface.h"
#include "Canvas2D.h"
#include "Material.h"
#include "SharedFrame.h"
#include "Menu.h"
#include "ShimAccessibility.h"
#include "ShimExternal.h"
#include "ShimPortal.h"
#include "ShimViews.h"
#include "ShimWeb.h"

#define BTRC_SHIM_TOOLKIT_ABI 1u

#include "ShimToolkitTypes.generated.h"

/* Only programs importing Shim.ShimWeb link the built-in web engine. */
extern const BtrcShimWebFamily btrcShimBuiltinWeb;
const BtrcShimWebFamily* btrcShimSelectedWeb(const BtrcShimWebFamily* builtin);

/* The size of ABI 1's first table, which ended at sharedFrame: the
 * smallest the dispatcher takes. Members past a table's size are absent. */
#define BTRC_SHIM_TOOLKIT_FIRST_SIZE ((unsigned int)offsetof(BtrcShimToolkit, accessibility))

/* What a toolkit module exports. */
typedef BtrcShimModule_entry_fn BtrcShimToolkitEntryFn;

#if defined(_WIN32)
#define BTRC_SHIM_TOOLKIT_EXPORT __declspec(dllexport)
#else
#define BTRC_SHIM_TOOLKIT_EXPORT __attribute__((visibility("default")))
#endif

#endif
