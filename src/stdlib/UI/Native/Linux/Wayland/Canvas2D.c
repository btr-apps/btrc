/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
/* The canvas control of the Wayland provider. There is no 2D library to
 * hand the drawing to, so the provider's own rasterizer draws it into
 * memory once, at the control's backing size, and the scene composes those
 * pixels with the controls around it every time it presents the window.
 * The drawing is rasterized again only when it, the control's size or the
 * backing scale changes. */
#include "../../Shim/ShimBuiltinNames.h"
#include "Drawn.h"
#include "ButtonHost.h"
#include "../../Canvas2DRaster.h"
#include "../../Shim/Canvas2D.h"
#include "../../../Fonts/Linux/Fonts/SystemText.h"
#include <limits.h>
#include <stdlib.h>

static bool rasterize(const BtrcCanvasList *list, unsigned char *pixels, int width, int height, double scale);
static BtrcShimControl *adoptCanvas(unsigned int id, void *canvas);

#include "WaylandCanvasPolicy.generated.h"

static bool rasterize(const BtrcCanvasList *list, unsigned char *pixels, int width, int height, double scale) {
    static const BtrcCanvasTextSource source = {NULL, shape, releaseGlyphs};
    return btrcCanvasRasterize(list, pixels, width, height, scale, &source);
}

static BtrcShimControl *adoptCanvas(unsigned int id, void *canvas) {
    static const BtrcWaylandDrawnMethods methods = {destroy, pixels};
    return btrcWaylandAdoptDrawn(id, canvas, &methods);
}
