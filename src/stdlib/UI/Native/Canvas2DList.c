/* C and Qt's C++ painter share the same callback ABI. */
#include "Canvas2DList.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

static bool canvasFinite(double value) { return isfinite(value); }
static void canvasSave(const BtrcCanvasPainter *p) { p->save(p->context); }
static void canvasRestore(const BtrcCanvasPainter *p) { p->restore(p->context); }
static void canvasTransform(const BtrcCanvasPainter *p, const double *matrix) { p->transform(p->context, matrix); }
static void canvasClip(const BtrcCanvasPainter *p, const BtrcCanvasShape *shape) { p->clip(p->context, shape); }
static void canvasFill(const BtrcCanvasPainter *p, const BtrcCanvasShape *shape) { p->fill(p->context, shape); }
static void canvasStroke(const BtrcCanvasPainter *p, const BtrcCanvasShape *shape) { p->stroke(p->context, shape); }
static void canvasFillColor(const BtrcCanvasPainter *p, const double *rgba) { p->fillColor(p->context, rgba); }
static void canvasStrokeColor(const BtrcCanvasPainter *p, const double *rgba) { p->strokeColor(p->context, rgba); }
static void canvasStrokeWidth(const BtrcCanvasPainter *p, double width) { p->strokeWidth(p->context, width); }

static void canvasLinear(const BtrcCanvasPainter *p, const double *line, const BtrcCanvasStop *stops, int count) {
	p->fillLinear(p->context, line, stops, count);
}

static void canvasRadial(const BtrcCanvasPainter *p, const double *circle, const BtrcCanvasStop *stops, int count) {
	p->fillRadial(p->context, circle, stops, count);
}

static void canvasText(const BtrcCanvasPainter *p, const char *text, const double *at, int weight) {
	p->text(p->context, text, at[0], at[1], at[2], weight);
}

static void canvasDrawImage(const BtrcCanvasPainter *p, int index, const BtrcCanvasImage *image, const BtrcCanvasShape *box) {
	p->image(p->context, index, image, box->x, box->y, box->width, box->height);
}

#include "Canvas2DListPolicy.generated.h"

void btrcCanvasListReset(BtrcCanvasList *list) { canvasReset(list); }
void btrcCanvasListNumber(BtrcCanvasList *list, double value) { canvasRecordNumber(list, value); }

void btrcCanvasListImage(BtrcCanvasList *list, const unsigned char *rgba, int width, int height) {
	canvasRecordImage(list, rgba, width, height);
}

bool btrcCanvasListCheck(BtrcCanvasList *list) { return canvasCheck(list); }

void btrcCanvasListReplay(const BtrcCanvasList *list, const BtrcCanvasPainter *painter) { canvasReplay(list, painter); }
