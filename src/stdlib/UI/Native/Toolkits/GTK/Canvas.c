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

/* A canvas has slots, the pointer targets for its holes, a possible base
 * (btrcGtkCanvasSetBase) and the popovers GTK keeps with their parent. */

/* A slot: one control, clipped. The slot is allocated the visible part of
 * the control's frame; the control keeps its whole frame behind it. */
struct _BtrcGtkSlot {
	GtkWidget parent;
	GtkWidget* control;
	/* The control's frame and its clip, in canvas coordinates. */
	GdkRectangle frame;
	GdkRectangle clip;
	bool placed;
};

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
	BtrcGtkSlot* slot = BTRC_GTK_SLOT(widget);
	(void)width;
	(void)height;
	(void)baseline;
	if (slot->control == NULL) { return; }
	GdkRectangle visible;
	if (!gdk_rectangle_intersect(&slot->frame, &slot->clip, &visible)) { return; }
	/* A widget is never allocated less than its minimum, which GTK reports
	 * as an error: a frame smaller than that keeps its leading edge and its
	 * middle, and the slot clips what lies outside it. */
	int minimumWidth = 0;
	int minimumHeight = 0;
	gtk_widget_measure(slot->control, GTK_ORIENTATION_HORIZONTAL, -1, &minimumWidth, NULL, NULL, NULL);
	int wide = slot->frame.width < minimumWidth ? minimumWidth : slot->frame.width;
	gtk_widget_measure(slot->control, GTK_ORIENTATION_VERTICAL, wide, &minimumHeight, NULL, NULL, NULL);
	int tall = slot->frame.height < minimumHeight ? minimumHeight : slot->frame.height;
	GtkAllocation inside = {slot->frame.x - visible.x, slot->frame.y - visible.y - (tall - slot->frame.height) / 2, wide, tall};
	gtk_widget_size_allocate(slot->control, &inside, -1);
}

static void btrc_gtk_slot_dispose(GObject* object) {
	BtrcGtkSlot* slot = BTRC_GTK_SLOT(object);
	if (slot->control != NULL) { gtk_widget_unparent(slot->control); slot->control = NULL; }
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
	slot->control = control;
	gtk_widget_set_parent(control, GTK_WIDGET(slot));
	return GTK_WIDGET(slot);
}

/* Another widget in the slot; the one it held leaves it. */
void btrcGtkSlotSetChild(GtkWidget* widget, GtkWidget* control) {
	BtrcGtkSlot* slot = BTRC_GTK_SLOT(widget);
	if (slot->control == control) { return; }
	if (slot->control != NULL) { gtk_widget_unparent(slot->control); }
	slot->control = control;
	if (control != NULL) { gtk_widget_set_parent(control, widget); }
	gtk_widget_queue_allocate(widget);
}

/* A hole: a rectangle where BTRC's drawn content (a GPU view) shows
 * through everything placed before it. `below` counts the slots placed
 * before the hole, which are the ones it lies above. */
typedef struct BtrcGtkHole {
	GdkRectangle area;
	int below;
	GtkWidget* target;
} BtrcGtkHole;

struct _BtrcGtkCanvas {
	GtkWidget parent;
	/* The slot the placement in progress last placed; the next goes above it. */
	GtkWidget* placedLast;
	int placedCount;
	GArray* holes;
	guint placedHoles;
	bool layoutChanged;
	/* A picture of BTRC's drawn content: its software frames, and its GPU
	 * frames where they cannot be shown on a surface below the window (X11). */
	GdkTexture* picture;
	/* A view that fills the canvas below every slot (a split view), and the
	 * canvases inside it whose holes it shows the drawn content through. */
	GtkWidget* base;
	GPtrArray* inner;
	/* What the canvas asks for: nothing in a window, the size BTRC gave a
	 * popover's or a dialog's content. */
	int naturalWidth;
	int naturalHeight;
};

G_DEFINE_FINAL_TYPE(BtrcGtkCanvas, btrc_gtk_canvas, GTK_TYPE_WIDGET)

enum { BTRC_GTK_CANVAS_RESIZED, BTRC_GTK_CANVAS_SIGNALS };
static guint btrcGtkCanvasSignals[BTRC_GTK_CANVAS_SIGNALS];

static void btrc_gtk_canvas_measure(GtkWidget* widget, GtkOrientation orientation, int forSize, int* minimum, int* natural, int* minimumBaseline, int* naturalBaseline) {
	BtrcGtkCanvas* canvas = BTRC_GTK_CANVAS(widget);
	(void)forSize;
	*minimum = 0;
	*natural = orientation == GTK_ORIENTATION_HORIZONTAL ? canvas->naturalWidth : canvas->naturalHeight;
	*minimumBaseline = -1;
	*naturalBaseline = -1;
}

static void btrcGtkCanvasAllocateSlots(GtkWidget* widget) {
	BtrcGtkCanvas* canvas = BTRC_GTK_CANVAS(widget);
	if (canvas->base != NULL) {
		GtkAllocation whole = {0, 0, gtk_widget_get_width(widget), gtk_widget_get_height(widget)};
		gtk_widget_measure(canvas->base, GTK_ORIENTATION_HORIZONTAL, -1, NULL, NULL, NULL, NULL);
		gtk_widget_size_allocate(canvas->base, &whole, -1);
	}
	for (guint index = 0; index < canvas->holes->len; index++) {
		BtrcGtkHole* hole = &g_array_index(canvas->holes, BtrcGtkHole, index);
		gtk_widget_measure(hole->target, GTK_ORIENTATION_HORIZONTAL, -1, NULL, NULL, NULL, NULL);
		gtk_widget_size_allocate(hole->target, &hole->area, -1);
	}
	int slotIndex = 0;
	for (GtkWidget* child = gtk_widget_get_first_child(widget); child != NULL; child = gtk_widget_get_next_sibling(child)) {
		if (GTK_IS_POPOVER(child)) { gtk_popover_present(GTK_POPOVER(child)); }
		if (!BTRC_GTK_IS_SLOT(child)) { continue; }
		BtrcGtkSlot* slot = BTRC_GTK_SLOT(child);
		GdkRectangle visible;
		bool shown = slot->placed && gdk_rectangle_intersect(&slot->frame, &slot->clip, &visible);
		/* A fully covered control should not take keyboard focus either. */
		for (guint index = 0; shown && index < canvas->holes->len; index++) {
			const BtrcGtkHole* hole = &g_array_index(canvas->holes, BtrcGtkHole, index);
			GdkRectangle overlap;
			if (hole->below > slotIndex && gdk_rectangle_intersect(&hole->area, &visible, &overlap) && gdk_rectangle_equal(&overlap, &visible)) { shown = false; }
		}
		slotIndex++;
		gtk_widget_set_child_visible(child, shown);
		if (!shown) { continue; }
		gtk_widget_measure(child, GTK_ORIENTATION_HORIZONTAL, -1, NULL, NULL, NULL, NULL);
		gtk_widget_size_allocate(child, &visible, -1);
	}
}

static void btrc_gtk_canvas_size_allocate(GtkWidget* widget, int width, int height, int baseline) {
	(void)baseline;
	btrcGtkCanvasAllocateSlots(widget);
	g_signal_emit(widget, btrcGtkCanvasSignals[BTRC_GTK_CANVAS_RESIZED], 0, width, height);
}

/* Draw one slot. Where the drawn content lies on a surface below the window,
 * a hole above the slot is cut out of it, so the surface shows through. */
static void btrcGtkCanvasSnapshotSlot(BtrcGtkCanvas* canvas, GtkWidget* child, int index, GtkSnapshot* snapshot, bool cut) {
	BtrcGtkSlot* slot = BTRC_GTK_SLOT(child);
	GdkRectangle visible;
	bool holed = false;
	if (!gtk_widget_get_child_visible(child) || !gdk_rectangle_intersect(&slot->frame, &slot->clip, &visible)) { return; }
	for (guint at = 0; cut && at < canvas->holes->len && !holed; at++) {
		const BtrcGtkHole* hole = &g_array_index(canvas->holes, BtrcGtkHole, at);
		holed = hole->below > index && gdk_rectangle_intersect(&hole->area, &visible, NULL);
	}
	if (!holed) { gtk_widget_snapshot_child(GTK_WIDGET(canvas), child, snapshot); return; }
	GdkRGBA solid = {1.0f, 1.0f, 1.0f, 1.0f};
	gtk_snapshot_push_mask(snapshot, GSK_MASK_MODE_INVERTED_ALPHA);
	for (guint at = 0; at < canvas->holes->len; at++) {
		const BtrcGtkHole* hole = &g_array_index(canvas->holes, BtrcGtkHole, at);
		if (hole->below > index) { gtk_snapshot_append_color(snapshot, &solid, &GRAPHENE_RECT_INIT((float)hole->area.x, (float)hole->area.y, (float)hole->area.width, (float)hole->area.height)); }
	}
	gtk_snapshot_pop(snapshot);
	gtk_widget_snapshot_child(GTK_WIDGET(canvas), child, snapshot);
	gtk_snapshot_pop(snapshot);
}

/* Each hole of the canvases inside the base, in this canvas's coordinates. */
static GArray* btrcGtkCanvasInnerHoles(BtrcGtkCanvas* canvas) {
	GArray* holes = g_array_new(FALSE, FALSE, sizeof(GdkRectangle));
	for (guint index = 0; canvas->inner != NULL && index < canvas->inner->len; index++) {
		BtrcGtkCanvas* inner = g_ptr_array_index(canvas->inner, index);
		graphene_point_t origin;
		if (!gtk_widget_get_mapped(GTK_WIDGET(inner)) || !gtk_widget_compute_point(GTK_WIDGET(inner), GTK_WIDGET(canvas), &GRAPHENE_POINT_INIT(0.0f, 0.0f), &origin)) { continue; }
		for (guint at = 0; at < inner->holes->len; at++) {
			GdkRectangle area = g_array_index(inner->holes, BtrcGtkHole, at).area;
			area.x += (int)origin.x;
			area.y += (int)origin.y;
			g_array_append_val(holes, area);
		}
	}
	return holes;
}

/* The base, with the holes of the canvases inside it cut out where the
 * drawn content lies on a surface below, and filled from the picture where
 * it is one. */
static void btrcGtkCanvasSnapshotBase(BtrcGtkCanvas* canvas, GtkSnapshot* snapshot, const graphene_rect_t* whole) {
	if (canvas->base == NULL || !gtk_widget_get_child_visible(canvas->base)) { return; }
	GArray* holes = btrcGtkCanvasInnerHoles(canvas);
	if (holes->len == 0) {
		gtk_widget_snapshot_child(GTK_WIDGET(canvas), canvas->base, snapshot);
	} else if (canvas->picture == NULL) {
		GdkRGBA solid = {1.0f, 1.0f, 1.0f, 1.0f};
		gtk_snapshot_push_mask(snapshot, GSK_MASK_MODE_INVERTED_ALPHA);
		for (guint at = 0; at < holes->len; at++) {
			const GdkRectangle* area = &g_array_index(holes, GdkRectangle, at);
			gtk_snapshot_append_color(snapshot, &solid, &GRAPHENE_RECT_INIT((float)area->x, (float)area->y, (float)area->width, (float)area->height));
		}
		gtk_snapshot_pop(snapshot);
		gtk_widget_snapshot_child(GTK_WIDGET(canvas), canvas->base, snapshot);
		gtk_snapshot_pop(snapshot);
	} else {
		gtk_widget_snapshot_child(GTK_WIDGET(canvas), canvas->base, snapshot);
		for (guint at = 0; at < holes->len; at++) {
			const GdkRectangle* area = &g_array_index(holes, GdkRectangle, at);
			gtk_snapshot_push_clip(snapshot, &GRAPHENE_RECT_INIT((float)area->x, (float)area->y, (float)area->width, (float)area->height));
			gtk_snapshot_append_texture(snapshot, canvas->picture, whole);
			gtk_snapshot_pop(snapshot);
		}
	}
	g_array_unref(holes);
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
	btrcGtkCanvasSnapshotBase(canvas, snapshot, &whole);
	int index = 0;
	for (GtkWidget* child = gtk_widget_get_first_child(widget); child != NULL; child = gtk_widget_get_next_sibling(child)) {
		if (!BTRC_GTK_IS_SLOT(child)) { continue; }
		btrcGtkCanvasSnapshotSlot(canvas, child, index, snapshot, canvas->picture == NULL);
		index++;
		for (guint at = 0; canvas->picture != NULL && at < canvas->holes->len; at++) {
			const BtrcGtkHole* hole = &g_array_index(canvas->holes, BtrcGtkHole, at);
			if (hole->below != index) { continue; }
			gtk_snapshot_push_clip(snapshot, &GRAPHENE_RECT_INIT((float)hole->area.x, (float)hole->area.y, (float)hole->area.width, (float)hole->area.height));
			gtk_snapshot_append_texture(snapshot, canvas->picture, &whole);
			gtk_snapshot_pop(snapshot);
		}
	}
}

static void btrc_gtk_canvas_dispose(GObject* object) {
	GtkWidget* child = NULL;
	g_clear_object(&BTRC_GTK_CANVAS(object)->picture);
	g_clear_pointer(&BTRC_GTK_CANVAS(object)->holes, g_array_unref);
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

static void btrc_gtk_canvas_init(BtrcGtkCanvas* canvas) { canvas->holes = g_array_new(FALSE, FALSE, sizeof(BtrcGtkHole)); }

GtkWidget* btrcGtkCanvasNew(void) { return g_object_new(BTRC_GTK_TYPE_CANVAS, NULL); }

/* A placement names, back to front, every control the canvas shows. */
void btrcGtkCanvasBegin(GtkWidget* canvas) {
	BtrcGtkCanvas* self = BTRC_GTK_CANVAS(canvas);
	self->placedLast = self->base;
	self->placedCount = 0;
	self->placedHoles = 0;
	self->layoutChanged = false;
	for (GtkWidget* child = gtk_widget_get_first_child(canvas); child != NULL; child = gtk_widget_get_next_sibling(child)) {
		if (BTRC_GTK_IS_SLOT(child)) { BTRC_GTK_SLOT(child)->placed = false; }
	}
}

static int btrcGtkCanvasEdge(double value) { return (int)floor(value + 0.5); }

static GdkRectangle btrcGtkCanvasRectangle(double x, double y, double width, double height) {
	GdkRectangle rectangle;
	rectangle.x = btrcGtkCanvasEdge(x);
	rectangle.y = btrcGtkCanvasEdge(y);
	rectangle.width = btrcGtkCanvasEdge(x + width) - rectangle.x;
	rectangle.height = btrcGtkCanvasEdge(y + height) - rectangle.y;
	return rectangle;
}

void btrcGtkCanvasPlace(GtkWidget* canvas, GtkWidget* slotWidget, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	BtrcGtkCanvas* self = BTRC_GTK_CANVAS(canvas);
	BtrcGtkSlot* slot = BTRC_GTK_SLOT(slotWidget);
	GtkWidget* parent = gtk_widget_get_parent(slotWidget);
	if (parent != canvas) {
		if (parent != NULL) { gtk_widget_unparent(slotWidget); }
		gtk_widget_insert_after(slotWidget, canvas, self->placedLast);
		self->layoutChanged = true;
	} else if (gtk_widget_get_prev_sibling(slotWidget) != self->placedLast) {
		gtk_widget_insert_after(slotWidget, canvas, self->placedLast);
		self->layoutChanged = true;
	}
	self->placedLast = slotWidget;
	self->placedCount++;
	slot->placed = true;
	/* The clipping widget must let a pointer through wherever its child
	 * does, for example a label on top of a button. */
	if (slot->control != NULL) { gtk_widget_set_can_target(slotWidget, gtk_widget_get_can_target(slot->control)); }
	GdkRectangle frame = btrcGtkCanvasRectangle(x, y, width, height);
	GdkRectangle clip = btrcGtkCanvasRectangle(clipX, clipY, clipWidth, clipHeight);
	if (!gdk_rectangle_equal(&frame, &slot->frame) || !gdk_rectangle_equal(&clip, &slot->clip)) {
		slot->frame = frame;
		slot->clip = clip;
		self->layoutChanged = true;
		gtk_widget_queue_allocate(slotWidget);
	}
}

/* A hole above everything placed so far: the part of the frame its clip leaves. */
void btrcGtkCanvasPlaceHole(GtkWidget* canvas, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	BtrcGtkCanvas* self = BTRC_GTK_CANVAS(canvas);
	GdkRectangle frame = btrcGtkCanvasRectangle(x, y, width, height);
	GdkRectangle clip = btrcGtkCanvasRectangle(clipX, clipY, clipWidth, clipHeight);
	BtrcGtkHole hole;
	if (!gdk_rectangle_intersect(&frame, &clip, &hole.area)) { return; }
	hole.below = self->placedCount;
	/* A new frame on the GPU surface need not redraw the GTK window.
	 * Keep each hole until its area or its place in the stack changes. */
	guint index = self->placedHoles++;
	/* A snapshot mask clips pixels only. An empty box at the same depth
	 * lets the canvas receive clicks here instead of a covered control.
	 * Later controls still sit above it. */
	hole.target = index < self->holes->len ? g_array_index(self->holes, BtrcGtkHole, index).target : gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
	if (gtk_widget_get_parent(hole.target) != canvas || gtk_widget_get_prev_sibling(hole.target) != self->placedLast) {
		gtk_widget_insert_after(hole.target, canvas, self->placedLast);
		self->layoutChanged = true;
	}
	self->placedLast = hole.target;
	if (index < self->holes->len) {
		BtrcGtkHole* previous = &g_array_index(self->holes, BtrcGtkHole, index);
		if (previous->below == hole.below && gdk_rectangle_equal(&previous->area, &hole.area)) { return; }
		*previous = hole;
	} else { g_array_append_val(self->holes, hole); }
	self->layoutChanged = true;
	gtk_widget_queue_draw(canvas);
}

/* What the placement did not name leaves the canvas. */
void btrcGtkCanvasEnd(GtkWidget* canvas) {
	BtrcGtkCanvas* self = BTRC_GTK_CANVAS(canvas);
	if (self->placedHoles < self->holes->len) {
		for (guint index = self->placedHoles; index < self->holes->len; index++) {
			gtk_widget_unparent(g_array_index(self->holes, BtrcGtkHole, index).target);
		}
		g_array_set_size(self->holes, self->placedHoles);
		self->layoutChanged = true;
		gtk_widget_queue_draw(canvas);
	}
	GtkWidget* child = gtk_widget_get_first_child(canvas);
	while (child != NULL) {
		GtkWidget* next = gtk_widget_get_next_sibling(child);
		if (BTRC_GTK_IS_SLOT(child) && !BTRC_GTK_SLOT(child)->placed) {
			gtk_widget_unparent(child);
			self->layoutChanged = true;
		}
		child = next;
	}
	if (self->layoutChanged) { gtk_widget_queue_allocate(canvas); }
}

bool btrcGtkSlotPlaced(GtkWidget* slot) { return BTRC_GTK_IS_SLOT(slot) && BTRC_GTK_SLOT(slot)->placed; }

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
	BTRC_GTK_CANVAS(canvas)->naturalWidth = width < 0 ? 0 : width;
	BTRC_GTK_CANVAS(canvas)->naturalHeight = height < 0 ? 0 : height;
	gtk_widget_queue_resize(canvas);
}

/* The bottom right corner of the placed controls: the room they take. */
void btrcGtkCanvasExtent(GtkWidget* canvas, int* width, int* height) {
	*width = 0;
	*height = 0;
	for (GtkWidget* child = gtk_widget_get_first_child(canvas); child != NULL; child = gtk_widget_get_next_sibling(child)) {
		if (!BTRC_GTK_IS_SLOT(child) || !BTRC_GTK_SLOT(child)->placed) { continue; }
		const GdkRectangle* frame = &BTRC_GTK_SLOT(child)->frame;
		*width = MAX(*width, frame->x + frame->width);
		*height = MAX(*height, frame->y + frame->height);
	}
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
	int index = 0;
	btrcGtkCanvasSnapshotBase(BTRC_GTK_CANVAS(canvas), snapshot, &GRAPHENE_RECT_INIT(0.0f, 0.0f, (float)gtk_widget_get_width(canvas), (float)gtk_widget_get_height(canvas)));
	for (GtkWidget* child = gtk_widget_get_first_child(canvas); child != NULL; child = gtk_widget_get_next_sibling(child)) {
		if (!BTRC_GTK_IS_SLOT(child)) { continue; }
		btrcGtkCanvasSnapshotSlot(BTRC_GTK_CANVAS(canvas), child, index, snapshot, true);
		index++;
	}
}

/* A window that was shown and has not been laid out yet has no frames for its
 * controls: its first layout follows the display's answer, which only the
 * loop hears. A capture taken straight after showing turns the loop until
 * that layout, as a person's first look at the window would follow it. */
void btrcGtkCanvasAwaitLayout(GtkWidget* canvas) {
	GtkRoot* shown = gtk_widget_get_root(canvas);
	gint64 deadline = g_get_monotonic_time() + 2 * G_TIME_SPAN_SECOND;
	while (shown != NULL && gtk_widget_get_visible(GTK_WIDGET(shown)) && (gtk_widget_get_width(canvas) <= 0 || gtk_widget_get_height(canvas) <= 0) && g_get_monotonic_time() < deadline) { btrcGtkTurn(); }
}

#pragma GCC visibility pop
