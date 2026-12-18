/* btrc-native-justification: abi — the shim's C contract, which every platform toolkit implements and the BTRC providers bind. */
#ifndef BTRC_SHIM_SURFACE_H
#define BTRC_SHIM_SURFACE_H
/* The surface a window's drawn content is presented on, described for the
 * GPU driver (docs/design/gpu-native.md, section 5.7). The driver's backend
 * makes and owns the swapchain; the shim only names the window system's
 * objects. It is a header of its own because it names the driver's records. */
#include <stdbool.h>
#include "../../../../runtime/gpu/btrc_gpu_driver.h"
#include "Shim.h"

/* Fills `source` for the window's content surface. False when the window has
 * no native surface yet. The handles are borrowed: the window must outlive
 * every driver surface made from them. UI thread. */
bool btrcShimWindowSurfaceSource(BtrcShimWindowRef window, BtrcGpuSurfaceSource* source);

/* An independent native GPU surface for one GPU view inside a window
 * (Wayland subsurface on Linux, DirectComposition visual + child HWND on
 * Windows). When absent or unavailable, ShimGPUView falls back to an
 * offscreen texture composited by the window. */
typedef struct BtrcShimChildSurface BtrcShimChildSurface;
typedef BtrcShimChildSurface* BtrcShimChildSurfaceRef;

/* Creates a child GPU surface attached to `window`, initially hidden, or NULL
 * when the active toolkit does not support per-view surfaces. UI thread. */
BtrcShimChildSurfaceRef btrcShimChildSurfaceCreate(BtrcShimWindowRef window);

/* Fills `source` for a child GPU surface. The handles are borrowed until
 * btrcShimChildSurfaceDestroy. UI thread. */
bool btrcShimChildSurfaceSource(BtrcShimChildSurfaceRef surface, BtrcGpuSurfaceSource* source);

/* Places `surface` in logical window coordinates (x, y, width, height) and
 * updates visibility. Called only when geometry or visibility changes. UI thread. */
void btrcShimChildSurfacePlace(BtrcShimChildSurfaceRef surface, double x, double y, double width, double height, bool visible);

/* Destroys a child GPU surface. Any driver swapchain created from its source
 * must be closed first. UI thread. */
void btrcShimChildSurfaceDestroy(BtrcShimChildSurfaceRef surface);

/* Android can replace a queue while its view stays attached. Zero while
 * unavailable. Other providers keep their existing per-window surface. */
#ifdef __ANDROID__
int btrcAndroidSurfaceGeneration(BtrcShimWindowRef window);
#else
static inline int btrcAndroidSurfaceGeneration(BtrcShimWindowRef window) { (void)window; return 1; }
#endif
#endif
