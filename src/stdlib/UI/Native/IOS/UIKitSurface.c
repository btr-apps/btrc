/* The driver surface of a UIKit window's drawn content; ../Shim/ShimSurface.h is the contract. */
#include "../Shim/ShimSurface.h"

/* The CAMetalLayer of the window's content view, as UIKitShim.m has it: this
 * file names the driver's records and nothing of UIKit. */
void* btrcUIKitContentLayer(BtrcShimWindow* window);

/* Metal presents on the layer, on a device and in the simulator. */
bool btrcShimWindowSurfaceSource(BtrcShimWindow* window, BtrcGpuSurfaceSource* source) {
	if (window == NULL || source == NULL) { return false; }
	void* layer = btrcUIKitContentLayer(window);
	if (layer == NULL) { return false; }
	*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_METAL_LAYER, .first = layer, .second = NULL};
	return true;
}

BtrcShimChildSurface* btrcShimChildSurfaceCreate(BtrcShimWindow* window) { (void)window; return NULL; }
bool btrcShimChildSurfaceSource(BtrcShimChildSurface* surface, BtrcGpuSurfaceSource* source) { (void)surface; (void)source; return false; }
void btrcShimChildSurfacePlace(BtrcShimChildSurface* surface, double x, double y, double width, double height, bool visible) {
	(void)surface; (void)x; (void)y; (void)width; (void)height; (void)visible;
}
void btrcShimChildSurfaceDestroy(BtrcShimChildSurface* surface) { (void)surface; }
