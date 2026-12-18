/* btrc-native-justification: abi — the GPU driver ABI record BtrcGpuSurfaceSource carries its layer as an untyped pointer, which safe btrc cannot write.
 * The driver surface record of a view's Metal layer; MetalSurface.h is the contract. */
#include "MetalSurface.h"

#include <stddef.h>

BtrcGpuSurfaceSource btrcMetalLayerSurfaceSource(const BtrcMetalLayerSurface* surface) {
	BtrcGpuSurfaceSource source = {.kind = BTRC_GPU_SURFACE_METAL_LAYER, .reserved = 0u, .first = NULL, .second = NULL};
	if (surface != NULL) { source.first = surface->layer; }
	return source;
}
