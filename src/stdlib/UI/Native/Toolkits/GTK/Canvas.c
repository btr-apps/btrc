/* btrc-native-justification: abi — the GTK toolkit module fills the shim's C function table and connects GObject signals through type-erased GCallback, and [[native.toolkits]] builds only native sources, so it stays a dlopen'd C library that hosts without GTK can skip. */
/* Where BTRC's native controls live inside a window: a canvas that gives
 * each child exactly the frame BTRC's own layout computed, and a slot around
 * each control that clips it to what its ancestors show.
 *
 * GTK's own containers size children from what the children ask for. Here
 * BTRC has already decided every frame, so the canvas asks for nothing (a
 * window may shrink below its controls) and allocates what it is told. */
#include "Gtk.h"

/* The two widget types are this file's own: everything else holds a canvas
 * or a slot as a GtkWidget. Their type functions stay inside the module. */
#pragma GCC visibility push(hidden)
#define BTRC_GTK_TYPE_CANVAS (btrc_gtk_canvas_get_type())
G_DECLARE_FINAL_TYPE(BtrcGtkCanvas, btrc_gtk_canvas, BTRC_GTK, CANVAS, GtkWidget)
#define BTRC_GTK_TYPE_SLOT (btrc_gtk_slot_get_type())
G_DECLARE_FINAL_TYPE(BtrcGtkSlot, btrc_gtk_slot, BTRC_GTK, SLOT, GtkWidget)

struct CanvasSlot;
struct CanvasLayout;
static struct CanvasSlot* canvasSlot(void* child);
static struct CanvasLayout* innerLayout(void* canvas, void* child, int* x, int* y);

static GtkWidget* newHoleTarget(void) { return gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0); }

static int canvasMinimum(GtkWidget* child, bool vertical, int forSize) {
	int minimum = 0;
	gtk_widget_measure(child, vertical ? GTK_ORIENTATION_VERTICAL : GTK_ORIENTATION_HORIZONTAL, forSize, &minimum, NULL, NULL, NULL);
	return minimum;
}

static void canvasAllocate(GtkWidget* child, int x, int y, int width, int height, bool measure) {
	GtkAllocation bounds = {x, y, width, height};
	if (measure) { gtk_widget_measure(child, GTK_ORIENTATION_HORIZONTAL, -1, NULL, NULL, NULL, NULL); }
	gtk_widget_size_allocate(child, &bounds, -1);
}

static void presentPopover(GtkWidget* child) {
	if (GTK_IS_POPOVER(child)) { gtk_popover_present(GTK_POPOVER(child)); }
}

static void beginMask(GtkSnapshot* snapshot) { gtk_snapshot_push_mask(snapshot, GSK_MASK_MODE_INVERTED_ALPHA); }

static void snapshotArea(GtkSnapshot* snapshot, GdkTexture* picture, const graphene_rect_t* whole, int x, int y, int width, int height) {
	graphene_rect_t clip = GRAPHENE_RECT_INIT((float)x, (float)y, (float)width, (float)height);
	if (picture == NULL) {
		GdkRGBA solid = {1.0f, 1.0f, 1.0f, 1.0f};
		gtk_snapshot_append_color(snapshot, &solid, &clip);
	} else {
		gtk_snapshot_push_clip(snapshot, &clip);
		gtk_snapshot_append_texture(snapshot, picture, whole);
		gtk_snapshot_pop(snapshot);
	}
}

#include "GtkCanvasPolicy.generated.h"

struct _BtrcGtkSlot {
	GtkWidget parent;
	CanvasSlot layout;
};

static CanvasSlot* canvasSlot(void* child) {
	return BTRC_GTK_IS_SLOT(child) ? &BTRC_GTK_SLOT(child)->layout : NULL;
}

G_DEFINE_FINAL_TYPE(BtrcGtkSlot, btrc_gtk_slot, GTK_TYPE_WIDGET)

static void btrc_gtk_slot_measure(GtkWidget* widget, GtkOrientation orientation, int forSize, int* minimum, int* natural, int* minimumBaseline, int* naturalBaseline) {
	(void)widget;
	(void)orientation;
	(void)forSize;
	*minimum = 0;
	*natural = 0;
	*minimumBaseline = -1;
	*naturalBaseline = -1;
}

static void btrc_gtk_slot_size_allocate(GtkWidget* widget, int width, int height, int baseline) {
	(void)width;
	(void)height;
	(void)baseline;
	allocateControl(&BTRC_GTK_SLOT(widget)->layout);
}

static void btrc_gtk_slot_dispose(GObject* object) {
	BtrcGtkSlot* slot = BTRC_GTK_SLOT(object);
	if (slot->layout.control != NULL) { gtk_widget_unparent(slot->layout.control); slot->layout.control = NULL; }
	G_OBJECT_CLASS(btrc_gtk_slot_parent_class)->dispose(object);
}

static void btrc_gtk_slot_class_init(BtrcGtkSlotClass* class) {
	GtkWidgetClass* widget = GTK_WIDGET_CLASS(class);
	widget->measure = btrc_gtk_slot_measure;
	widget->size_allocate = btrc_gtk_slot_size_allocate;
	G_OBJECT_CLASS(class)->dispose = btrc_gtk_slot_dispose;
}

static void btrc_gtk_slot_init(BtrcGtkSlot* slot) { gtk_widget_set_overflow(GTK_WIDGET(slot), GTK_OVERFLOW_HIDDEN); }

GtkWidget* btrcGtkSlotNew(GtkWidget* control) {
	BtrcGtkSlot* slot = g_object_new(BTRC_GTK_TYPE_SLOT, NULL);
	slot->layout.control = control;
	gtk_widget_set_parent(control, GTK_WIDGET(slot));
	return GTK_WIDGET(slot);
}

/* Another widget in the slot; the one it held leaves it. */
void btrcGtkSlotSetChild(GtkWidget* widget, GtkWidget* control) {
	BtrcGtkSlot* slot = BTRC_GTK_SLOT(widget);
	if (slot->layout.control == control) { return; }
	if (slot->layout.control != NULL) { gtk_widget_unparent(slot->layout.control); }
	slot->layout.control = control;
	if (control != NULL) { gtk_widget_set_parent(control, widget); }
	gtk_widget_queue_allocate(widget);
}

struct _BtrcGtkCanvas {
	GtkWidget parent;
	CanvasLayout layout;
	GdkTexture* picture;
	GtkWidget* base;
	GPtrArray* inner;
};

static CanvasLayout* innerLayout(void* canvas, void* child, int* x, int* y) {
	graphene_point_t origin;
	if (!gtk_widget_get_mapped(child) || !gtk_widget_compute_point(child, canvas, &GRAPHENE_POINT_INIT(0.0f, 0.0f), &origin)) { return NULL; }
	*x = (int)origin.x;
	*y = (int)origin.y;
	return &BTRC_GTK_CANVAS(child)->layout;
}

G_DEFINE_FINAL_TYPE(BtrcGtkCanvas, btrc_gtk_canvas, GTK_TYPE_WIDGET)

enum { BTRC_GTK_CANVAS_RESIZED, BTRC_GTK_CANVAS_SIGNALS };
static guint btrcGtkCanvasSignals[BTRC_GTK_CANVAS_SIGNALS];

static void btrc_gtk_canvas_measure(GtkWidget* widget, GtkOrientation orientation, int forSize, int* minimum, int* natural, int* minimumBaseline, int* naturalBaseline) {
	BtrcGtkCanvas* canvas = BTRC_GTK_CANVAS(widget);
	(void)forSize;
	*minimum = 0;
	*natural = orientation == GTK_ORIENTATION_HORIZONTAL ? canvas->layout.naturalWidth : canvas->layout.naturalHeight;
	*minimumBaseline = -1;
	*naturalBaseline = -1;
}

static void btrcGtkCanvasAllocateSlots(GtkWidget* widget) {
	BtrcGtkCanvas* canvas = BTRC_GTK_CANVAS(widget);
	allocateCanvas(&canvas->layout, widget, canvas->base);
}

static void btrc_gtk_canvas_size_allocate(GtkWidget* widget, int width, int height, int baseline) {
	(void)baseline;
	btrcGtkCanvasAllocateSlots(widget);
	g_signal_emit(widget, btrcGtkCanvasSignals[BTRC_GTK_CANVAS_RESIZED], 0, width, height);
}

static void snapshotChildren(BtrcGtkCanvas* canvas, GtkSnapshot* snapshot, const graphene_rect_t* whole, bool controlsOnly) {
	GPtrArray* inner = canvas->inner;
	snapshotBase(canvas, canvas->base, inner == NULL ? NULL : inner->pdata, inner == NULL ? 0 : inner->len, canvas->picture, snapshot, whole);
	snapshotSlots(&canvas->layout, canvas, controlsOnly ? NULL : canvas->picture, snapshot, whole);
}

/* What the window shows. Where the drawn content is on a surface below, the
 * canvas draws only the controls, each with the holes above it cut out. GTK
 * presents nothing for a window whose picture is empty, and a window that
 * has presented nothing is never put on the screen, so there is always one
 * pixel, a 255th opaque. Where the drawn content arrives as a picture (X11),
 * the canvas draws that first and then, at each hole's place among the
 * controls, the part of the picture the hole shows. */
static void btrc_gtk_canvas_snapshot(GtkWidget* widget, GtkSnapshot* snapshot) {
	BtrcGtkCanvas* canvas = BTRC_GTK_CANVAS(widget);
	graphene_rect_t whole = GRAPHENE_RECT_INIT(0.0f, 0.0f, (float)gtk_widget_get_width(widget), (float)gtk_widget_get_height(widget));
	if (canvas->picture != NULL) {
		gtk_snapshot_append_texture(snapshot, canvas->picture, &whole);
	} else {
		GdkRGBA faint = {0.0f, 0.0f, 0.0f, 1.0f / 255.0f};
		gtk_snapshot_append_color(snapshot, &faint, &GRAPHENE_RECT_INIT(0.0f, 0.0f, 1.0f, 1.0f));
	}
	snapshotChildren(canvas, snapshot, &whole, false);
}

static void btrc_gtk_canvas_dispose(GObject* object) {
	GtkWidget* child = NULL;
	g_clear_object(&BTRC_GTK_CANVAS(object)->picture);
	g_clear_pointer(&BTRC_GTK_CANVAS(object)->layout.holes, g_free);
	g_clear_pointer(&BTRC_GTK_CANVAS(object)->inner, g_ptr_array_unref);
	BTRC_GTK_CANVAS(object)->base = NULL;
	while ((child = gtk_widget_get_first_child(GTK_WIDGET(object))) != NULL) { gtk_widget_unparent(child); }
	G_OBJECT_CLASS(btrc_gtk_canvas_parent_class)->dispose(object);
}

static void btrc_gtk_canvas_class_init(BtrcGtkCanvasClass* class) {
	GtkWidgetClass* widget = GTK_WIDGET_CLASS(class);
	widget->measure = btrc_gtk_canvas_measure;
	widget->size_allocate = btrc_gtk_canvas_size_allocate;
	widget->snapshot = btrc_gtk_canvas_snapshot;
	G_OBJECT_CLASS(class)->dispose = btrc_gtk_canvas_dispose;
	btrcGtkCanvasSignals[BTRC_GTK_CANVAS_RESIZED] = g_signal_new("resized", G_TYPE_FROM_CLASS(class), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL, G_TYPE_NONE, 2, G_TYPE_INT, G_TYPE_INT);
}

static void btrc_gtk_canvas_init(BtrcGtkCanvas* canvas) { (void)canvas; }

GtkWidget* btrcGtkCanvasNew(void) { return g_object_new(BTRC_GTK_TYPE_CANVAS, NULL); }

/* A placement names, back to front, every control the canvas shows. */
void btrcGtkCanvasBegin(GtkWidget* canvas) {
	BtrcGtkCanvas* self = BTRC_GTK_CANVAS(canvas);
	beginPlacement(&self->layout, canvas, self->base);
}

void btrcGtkCanvasPlace(GtkWidget* canvas, GtkWidget* slotWidget, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	placeSlot(&BTRC_GTK_CANVAS(canvas)->layout, canvas, slotWidget, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcGtkCanvasPlaceHole(GtkWidget* canvas, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	placeHole(&BTRC_GTK_CANVAS(canvas)->layout, canvas, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcGtkCanvasEnd(GtkWidget* canvas) { endPlacement(&BTRC_GTK_CANVAS(canvas)->layout, canvas); }

bool btrcGtkSlotPlaced(GtkWidget* slot) { return BTRC_GTK_IS_SLOT(slot) && BTRC_GTK_SLOT(slot)->layout.placed; }

/* Puts `base` below every slot, filling the canvas, or takes it away when
 * null. `inner` lists the canvases inside it whose holes show the drawn
 * content; the canvas keeps a reference to the list. */
void btrcGtkCanvasSetBase(GtkWidget* canvas, GtkWidget* base, GPtrArray* inner) {
	BtrcGtkCanvas* self = BTRC_GTK_CANVAS(canvas);
	if (self->base != NULL) { gtk_widget_unparent(self->base); }
	g_clear_pointer(&self->inner, g_ptr_array_unref);
	self->base = base;
	if (base != NULL) {
		gtk_widget_insert_after(base, canvas, NULL);
		self->inner = g_ptr_array_ref(inner);
	}
	gtk_widget_queue_allocate(canvas);
}

/* The size a canvas asks for, where something sizes itself to it. */
void btrcGtkCanvasSetNatural(GtkWidget* canvas, int width, int height) {
	setCanvasNatural(&BTRC_GTK_CANVAS(canvas)->layout, canvas, width, height);
}

/* The bottom right corner of the placed controls: the room they take. */
void btrcGtkCanvasExtent(GtkWidget* canvas, int* width, int* height) {
	canvasExtent(canvas, width, height);
}

/* Give every placed slot its frame now, not at GTK's next frame: a capture
 * taken right after a placement shows it. */
void btrcGtkCanvasSettle(GtkWidget* canvas) {
	if (gtk_widget_get_width(canvas) > 0 && gtk_widget_get_height(canvas) > 0) { btrcGtkCanvasAllocateSlots(canvas); }
}

/* Show a picture of BTRC's drawn content under the controls:
 * `pixels` is `width` by `height` RGBA, copied. */
void btrcGtkCanvasSetPicture(GtkWidget* widget, const unsigned char* pixels, int width, int height) {
	BtrcGtkCanvas* canvas = BTRC_GTK_CANVAS(widget);
	g_clear_object(&canvas->picture);
	if (pixels != NULL) {
		GBytes* bytes = g_bytes_new(pixels, (gsize)width * (gsize)height * 4u);
		canvas->picture = gdk_memory_texture_new(width, height, GDK_MEMORY_R8G8B8A8, bytes, (gsize)width * 4u);
		g_bytes_unref(bytes);
	}
	gtk_widget_queue_draw(widget);
}

/* The placed controls alone, as GTK draws them, each with the holes above
 * it cut out: what lies over a picture of the drawn content. */
void btrcGtkCanvasSnapshotControls(GtkWidget* canvas, GtkSnapshot* snapshot) {
	graphene_rect_t whole = GRAPHENE_RECT_INIT(0.0f, 0.0f, (float)gtk_widget_get_width(canvas), (float)gtk_widget_get_height(canvas));
	snapshotChildren(BTRC_GTK_CANVAS(canvas), snapshot, &whole, true);
}

/* A window that was shown and has not been laid out yet has no frames for its
 * controls: its first layout follows the display's answer, which only the
 * loop hears. A capture taken straight after showing turns the loop until
 * that layout, as a person's first look at the window would follow it. */
void btrcGtkCanvasAwaitLayout(GtkWidget* canvas) {
	awaitCanvasLayout(canvas);
}

#pragma GCC visibility pop
