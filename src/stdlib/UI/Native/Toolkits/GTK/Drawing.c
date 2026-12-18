/* btrc-native-justification: abi — the GTK toolkit module fills the shim's C function table and connects GObject signals through type-erased GCallback, and [[native.toolkits]] builds only native sources, so it stays a dlopen'd C library that hosts without GTK can skip. */
/* The canvas control of the GTK toolkit (Canvas2D.h): a drawing area that
 * keeps the recorded drawing and replays it through cairo, with text
 * through Pango, whenever GTK draws it. GTK redraws it at the window's
 * scale itself. */
#include "Gtk.h"
/* The list's own code, compiled here so that it stays inside the module:
 * the program may carry its own copy under the same names. */
#pragma GCC visibility push(hidden)
#include "../../Canvas2DList.c"
#pragma GCC visibility pop
#include "GtkControlsPolicy.generated.h"
#include "GtkDrawingPolicy.generated.h"

typedef struct Canvas {
	BtrcCanvasList list;
	/* The images as cairo surfaces, made the first time each is drawn. */
	void* surfaces[BTRC_CANVAS_IMAGE_LIMIT];
	GtkWidget* area;
} Canvas;

static void save(void* context) { cairo_save(((Painter*)context)->cairo); }

static void restore(void* context) { cairo_restore(((Painter*)context)->cairo); }

static void transform(void* context, const double m[6]) {
	cairo_matrix_t matrix;
	cairo_matrix_init(&matrix, m[0], m[1], m[2], m[3], m[4], m[5]);
	cairo_transform(((Painter*)context)->cairo, &matrix);
}

static void strokeWidth(void* context, double width) { cairo_set_line_width(((Painter*)context)->cairo, width); }

static void onDraw(GtkDrawingArea* area, cairo_t* cairo, int width, int height, gpointer data) {
	Canvas* canvas = data;
	(void)width;
	(void)height;
	if (!canvas->list.checked) { return; }
	Painter painter = {
		.surfaces = canvas->surfaces,
		.imageFormat = CAIRO_FORMAT_ARGB32,
		.filtering = CAIRO_FILTER_GOOD,
		.extend = CAIRO_EXTEND_PAD,
		.textScale = PANGO_SCALE,
		.cairo = cairo,
		.fill = cairo_pattern_create_rgba(0.0, 0.0, 0.0, 1.0),
		.stroke = cairo_pattern_create_rgba(0.0, 0.0, 0.0, 1.0),
		.text = gtk_widget_create_pango_context(GTK_WIDGET(area)),
	};
	cairo_save(cairo);
	cairo_set_line_join(cairo, CAIRO_LINE_JOIN_ROUND);
	cairo_set_line_cap(cairo, CAIRO_LINE_CAP_ROUND);
	cairo_set_line_width(cairo, 1.0);
	cairo_set_fill_rule(cairo, CAIRO_FILL_RULE_WINDING);
	BtrcCanvasPainter calls = {&painter, save, restore, transform, drawClip, drawFillColor, drawLinear, drawRadial, drawStrokeColor, strokeWidth, drawFill, drawStroke, drawText, drawImage};
	btrcCanvasListReplay(&canvas->list, &calls);
	cairo_restore(cairo);
	cairo_pattern_destroy(painter.fill);
	cairo_pattern_destroy(painter.stroke);
	g_object_unref(painter.text);
}

static void release(void* state) {
	Canvas* canvas = state;
	forgetSurfaces(canvas->surfaces, canvas->list.imageCount);
	btrcCanvasListReset(&canvas->list);
	free(canvas);
}

static BtrcShimControl* canvasCreate(unsigned int id) {
	Canvas* canvas = calloc(1, sizeof *canvas);
	if (canvas == NULL) { return NULL; }
	canvas->area = gtk_drawing_area_new();
	gtk_widget_set_can_target(canvas->area, FALSE);
	gtk_drawing_area_set_draw_func(GTK_DRAWING_AREA(canvas->area), onDraw, canvas, NULL);
	BtrcShimControl* control = btrcGtkControlNew(id, canvas->area);
	if (control == NULL) {
		free(canvas);
		return NULL;
	}
	btrcGtkControlOnDestroy(control, release, canvas);
	return control;
}

static void canvasBegin(BtrcShimControl* control) {
	Canvas* canvas = btrcGtkControlState(control);
	if (canvas == NULL) { return; }
	forgetSurfaces(canvas->surfaces, canvas->list.imageCount);
	btrcCanvasListReset(&canvas->list);
}

static void canvasNumber(BtrcShimControl* control, double value) {
	Canvas* canvas = btrcGtkControlState(control);
	if (canvas != NULL) { btrcCanvasListNumber(&canvas->list, value); }
}

static void canvasImage(BtrcShimControl* control, const unsigned char* rgba, int width, int height) {
	Canvas* canvas = btrcGtkControlState(control);
	if (canvas != NULL) { btrcCanvasListImage(&canvas->list, rgba, width, height); }
}

static bool canvasEnd(BtrcShimControl* control) {
	Canvas* canvas = btrcGtkControlState(control);
	if (canvas == NULL) { return false; }
	int recorded = canvas->list.imageCount;
	bool accepted = btrcCanvasListCheck(&canvas->list);
	if (!accepted) { forgetSurfaces(canvas->surfaces, recorded); }
	gtk_widget_queue_draw(canvas->area);
	return accepted;
}

const BtrcShimCanvasFamily btrcGtkCanvasFamily = {
	.size = sizeof(BtrcShimCanvasFamily),
	.canvasCreate = canvasCreate,
	.canvasBegin = canvasBegin,
	.canvasNumber = canvasNumber,
	.canvasImage = canvasImage,
	.canvasEnd = canvasEnd,
};
