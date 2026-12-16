#include "Canvas2DRaster.h"

#include <math.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#include "Canvas2DRasterPolicy.generated.h"

/* List replay validates the shape codes and bounds before calling the painter.
 * The policy copies the packed gradient stops into its paint state. */
_Static_assert((int)BTRC_CANVAS_RECT == (int)RasterShapeKind_CANVAS_RECT &&
	(int)BTRC_CANVAS_ROUNDED_RECT == (int)RasterShapeKind_CANVAS_ROUNDED_RECT &&
	(int)BTRC_CANVAS_PATH == (int)RasterShapeKind_CANVAS_PATH, "Canvas shape codes");
_Static_assert((int)BTRC_CANVAS_MOVE == (int)RasterStep_CANVAS_MOVE &&
	(int)BTRC_CANVAS_LINE == (int)RasterStep_CANVAS_LINE &&
	(int)BTRC_CANVAS_QUAD == (int)RasterStep_CANVAS_QUAD &&
	(int)BTRC_CANVAS_CUBIC == (int)RasterStep_CANVAS_CUBIC &&
	(int)BTRC_CANVAS_CLOSE == (int)RasterStep_CANVAS_CLOSE, "Canvas path codes");
_Static_assert(sizeof(((Raster *)0)->levels) / sizeof(Level) == BTRC_CANVAS_SAVE_LIMIT + 1, "Canvas save limit");
_Static_assert(sizeof(((Paint *)0)->stops) / sizeof(RasterStop) == BTRC_CANVAS_STOP_LIMIT, "Canvas gradient limit");
_Static_assert(sizeof(BtrcCanvasStop) == sizeof(RasterStop) &&
	offsetof(BtrcCanvasStop, offset) == offsetof(RasterStop, offset) &&
	offsetof(BtrcCanvasStop, red) == offsetof(RasterStop, color) &&
	offsetof(BtrcCanvasStop, green) == offsetof(RasterStop, color) + 1 * sizeof(double) &&
	offsetof(BtrcCanvasStop, blue) == offsetof(RasterStop, color) + 2 * sizeof(double) &&
	offsetof(BtrcCanvasStop, alpha) == offsetof(RasterStop, color) + 3 * sizeof(double), "Canvas gradient stop layout");

static RasterShape rasterShape(const BtrcCanvasShape *s) {
	return (RasterShape){(int)s->kind, s->x, s->y, s->width, s->height, s->radius, s->steps, s->stepCount};
}

static void clipShape(void *context, const BtrcCanvasShape *source) {
	RasterShape shape = rasterShape(source);
	clip(context, &shape);
}

static void fillShape(void *context, const BtrcCanvasShape *source) {
	RasterShape shape = rasterShape(source);
	fill(context, &shape);
}

static void strokeShape(void *context, const BtrcCanvasShape *source) {
	RasterShape shape = rasterShape(source);
	stroke(context, &shape);
}

static void fillLinear(void *context, const double line[4], const BtrcCanvasStop *stops, int count) {
	rasterGradient(context, false, line, stops, count);
}

static void fillRadial(void *context, const double circle[3], const BtrcCanvasStop *stops, int count) {
	rasterGradient(context, true, circle, stops, count);
}

static void image(void *context, int index, const BtrcCanvasImage *source, double x, double y, double width, double height) {
	(void)index;
	RasterImage bitmap = {source->pixels, source->width, source->height, true};
	rasterImage(context, &bitmap, x, y, width, height);
}

static void drawText(void *context, const char *utf8, double x, double y, double size, int weight) {
	const BtrcCanvasTextSource *text = ((Raster *)context)->text;
	if (!text) { return; }
	double density = rasterTextDensity(context, size);
	if (density == 0.0) { return; }
	BtrcCanvasGlyphs glyphs = {0};
	if (!text->shape(text->context, utf8, size, weight, density, &glyphs)) { return; }
	RasterGlyphs line = {
		{glyphs.pixels, glyphs.width, glyphs.height, glyphs.color},
		glyphs.left, glyphs.top, glyphs.ascent, glyphs.overlay,
	};
	drawGlyphs(context, x, y, density, &line);
	text->release(text->context, &glyphs);
}

bool btrcCanvasRasterize(const BtrcCanvasList *list, unsigned char *rgba, int width, int height, double scale, const BtrcCanvasTextSource *source) {
	Raster *raster = rasterBegin(rgba, width, height, scale, source);
	if (!raster) { return false; }
	if (!raster->failed) {
		BtrcCanvasPainter painter = {
			raster, save, restore, transform, clipShape, fillColor, fillLinear, fillRadial,
			strokeColor, strokeWidth, fillShape, strokeShape, drawText, image,
		};
		btrcCanvasListReplay(list, &painter);
	}
	return rasterEnd(raster);
}
