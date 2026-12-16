#include "WebCanvasSurface.h"

#include <stdlib.h>
#include <string.h>

#include "WebCanvasPolicy.generated.h"

BtrcGpuSurfaceSource btrcGpuWebCanvasSurfaceSource(const char* selector) {
    static WgSelector* selectors;
    return wg_canvas_source(&selectors, selector);
}
