/* The GTK toolkit's native controls: GTK and libadwaita widgets as the
 * theme draws them, placed at BTRC's frames. ShimControls.h is the contract. */
#include "Gtk.h"
#include "../ToolkitPicture.generated.h"
#include "GtkControlsPolicy.generated.h"

struct BtrcShimControl {
	unsigned int id;
	/* The widget a person sees, and the slot that holds the reference to it. */
	GtkWidget* widget;
	GtkWidget* slot;
	/* The window whose canvas shows it, or NULL. */
	BtrcShimWindow* window;
	/* Set when BTRC has let go of the control. GTK may keep the widget a
	 * while longer (a window keeps the widget that has the keyboard until it
	 * has told it otherwise), and this record lives exactly as long as the
	 * widget, so a signal that still arrives finds it and is dropped. */
	bool destroyed;
	int disabled;
	/* What another source keeps with the control, and how it lets go. */
	void (*release)(void* state);
	void* state;
	/* The label that carries the control's text, when it has one. */
	GtkWidget* title;
	/* A button's symbol: the widget that draws it and the shapes it draws. */
	GtkWidget* symbol;
	GArray* shapes;
	int role;
	/* A select's list, the popover that shows it, and whether Escape closed it. */
	GtkWidget* popover;
	GtkWidget* list;
	int popupState;
	bool focused;
	/* The text's look: its font, digits and colour. */
	double fontSize;
	bool fontBold;
	bool tabularDigits;
	bool colored;
	GdkRGBA color;
	/* A slider's colours. */
	bool accented;
	GdkRGBA accent;
	bool tracked;
	GdkRGBA track;
	/* A text field's composition in progress, and whether a change to its
	 * text is the program's own and so not reported. */
	char* preedit;
	bool silent;
	/* A fill's colour, corner radius and border. */
	GdkRGBA fill;
	double radius;
	GdkRGBA border;
	double borderWidth;
	/* A picture's cached Cairo surface and optional normalized crop rect. */
	cairo_surface_t* pictureSurface;
	int pictureWidth;
	int pictureHeight;
	PictureCrop crop;
};

/* Colours BTRC gives one control are rules for that control's own class
 * in one style sheet for the display: per-widget style providers are gone
 * from GTK 4's API. */
static GtkCssProvider* colors;
static GHashTable* colorRules;

static void restyle(BtrcShimControl* control, char* rule) {
	if (colorRules == NULL) { colorRules = g_hash_table_new_full(g_direct_hash, g_direct_equal, NULL, g_free); }
	if (colors == NULL) {
		colors = gtk_css_provider_new();
		gtk_style_context_add_provider_for_display(gdk_display_get_default(), GTK_STYLE_PROVIDER(colors), GTK_STYLE_PROVIDER_PRIORITY_APPLICATION + 1);
	}
	if (rule == NULL) { g_hash_table_remove(colorRules, control); }
	else { g_hash_table_replace(colorRules, control, rule); }
	GString* sheet = g_string_new(NULL);
	GHashTableIter rules;
	gpointer value = NULL;
	g_hash_table_iter_init(&rules, colorRules);
	while (g_hash_table_iter_next(&rules, NULL, &value)) { g_string_append(sheet, value); }
	gtk_css_provider_load_from_string(colors, sheet->str);
	g_string_free(sheet, TRUE);
}

static char* className(BtrcShimControl* control) { return g_strdup_printf("btrc-control-%p", (void*)control); }

static void releaseState(BtrcShimControl* control) {
	if (control->release != NULL) {
		void (*release)(void*) = control->release;
		control->release = NULL;
		release(control->state);
	}
}

static void removeRule(BtrcShimControl* control) {
	if (colorRules != NULL && g_hash_table_contains(colorRules, control)) { restyle(control, NULL); }
}

static void reportFocus(BtrcShimControl* control);
static void restyleSlider(BtrcShimControl* slider);
static void watchSelectRow(GtkWidget* row, GtkWidget* list);
static void connectText(BtrcShimControl* control);
static void connectSwitch(BtrcShimControl* control);
#define gtkControlRow(spacing) gtk_box_new(GTK_ORIENTATION_HORIZONTAL, (spacing))
#define centerControl(widget) gtk_widget_set_halign((widget), GTK_ALIGN_CENTER)
#define startControl(widget) gtk_widget_set_halign((widget), GTK_ALIGN_START)
#define centerVertically(widget) gtk_widget_set_valign((widget), GTK_ALIGN_CENTER)
#define ellipsizeControl(label) gtk_label_set_ellipsize(GTK_LABEL(label), PANGO_ELLIPSIZE_END)
#define controlFontSize(size) pango_attr_size_new_absolute((int)((size) * PANGO_SCALE + 0.5))
#define controlBold() pango_attr_weight_new(PANGO_WEIGHT_BOLD)
#define measureControl(widget, vertical, width, minimum, natural) \
	gtk_widget_measure((widget), (vertical) ? GTK_ORIENTATION_VERTICAL : GTK_ORIENTATION_HORIZONTAL, \
		(width), (minimum), (natural), NULL, NULL)

static GtkWidget* rowLabel(GtkWidget* row);
static GdkTexture* renderWidgets(GskRenderer* renderer, GskRenderNode* node, int width, int height);
static void downloadWidgets(GdkTexture* texture, unsigned char* destination, size_t stride);
static void wrapMode(GtkWidget* label, bool wrapping);
static void justifyLabel(GtkWidget* label, int alignment);
static GtkWidget* newLevel(void);
static void addSliderMark(GtkWidget* scale, double value);
static char* composeText(GtkWidget* widget, const char* text, const char* preedit);
static cairo_surface_t* pictureSurface(int width, int height);
static GtkWidget* newSegment(BtrcShimControl* control, const char* label, const char* symbol);

struct SymbolShape;
static void appendControlShape(BtrcShimControl* button, const struct SymbolShape* shape);

static BtrcShimControl* allocateControl(void) { return calloc(1, sizeof(BtrcShimControl)); }
static void attachRecord(BtrcShimControl* control);
static void connectButton(BtrcShimControl* control);
static void connectSelect(BtrcShimControl* control);
static void connectSlider(BtrcShimControl* control);
static void connectCanvas(BtrcShimControl* control, bool picture);
static void connectScrollbar(BtrcShimControl* control, GtkAdjustment* adjustment);
#define newControlShapes() g_array_new(FALSE, FALSE, sizeof(SymbolShape))
#define browseRows(list) gtk_list_box_set_selection_mode(GTK_LIST_BOX(list), GTK_SELECTION_BROWSE)
#define horizontalScale() gtk_scale_new(GTK_ORIENTATION_HORIZONTAL, NULL)
#define pictureArea() g_object_new(GTK_TYPE_DRAWING_AREA, "accessible-role", GTK_ACCESSIBLE_ROLE_IMG, NULL)
#define newScrollbar(vertical, adjustment) gtk_scrollbar_new((vertical) ? GTK_ORIENTATION_VERTICAL : GTK_ORIENTATION_HORIZONTAL, (adjustment))

#include "GtkWidgetPolicy.generated.h"

static void appendControlShape(BtrcShimControl* button, const SymbolShape* shape) {
	g_array_append_vals(button->shapes, shape, 1);
	gtk_widget_queue_draw(button->symbol);
}

static void onFocusEnter(GtkEventControllerFocus* controller, gpointer data) {
	(void)controller;
	controlFocusChanged(data, true);
}

static void onFocusLeave(GtkEventControllerFocus* controller, gpointer data) {
	(void)controller;
	controlFocusChanged(data, false);
}

/* A control a person can give the keyboard to says when it has it. */
static void reportFocus(BtrcShimControl* control) {
	GtkEventController* focus = gtk_event_controller_focus_new();
	g_signal_connect(focus, "enter", G_CALLBACK(onFocusEnter), control);
	g_signal_connect(focus, "leave", G_CALLBACK(onFocusLeave), control);
	gtk_widget_add_controller(control->widget, focus);
}

static void attachRecord(BtrcShimControl* control) {
	g_object_set_data_full(G_OBJECT(control->widget), "btrc-control-record", control, freeRecord);
}

GtkWidget* btrcGtkControlWidget(BtrcShimControl* control) { return control->widget; }

BtrcShimWindow* btrcGtkControlWindow(BtrcShimControl* control) { return control->window; }

void btrcGtkControlOnDestroy(BtrcShimControl* control, void (*release)(void* state), void* state) {
	control->release = release;
	control->state = state;
}

BtrcShimControl* btrcGtkControlNew(unsigned int id, GtkWidget* widget) {
	return newControl(id, widget, true);
}

BtrcShimControl* btrcGtkControlNewPart(unsigned int id, GtkWidget* widget) {
	return newControl(id, widget, false);
}

GtkWidget* btrcGtkControlSlot(BtrcShimControl* control) { return control->slot; }

/* The record moves to the new widget, which lives as long as it now. */
void btrcGtkControlReplaceWidget(BtrcShimControl* control, GtkWidget* widget) {
	replaceControlWidget(control, widget);
}

/* GTK's accessibility tree is the desktop's: AT-SPI reads the label. */
void btrcShimControlSetAccessibilityLabel(BtrcShimControl* control, const char* label) {
	if (!textPresent(label)) { gtk_accessible_reset_property(GTK_ACCESSIBLE(control->widget), GTK_ACCESSIBLE_PROPERTY_LABEL); }
	else { gtk_accessible_update_property(GTK_ACCESSIBLE(control->widget), GTK_ACCESSIBLE_PROPERTY_LABEL, label, -1); }
}

static GtkWidget* rowLabel(GtkWidget* row) { return gtk_list_box_row_get_child(GTK_LIST_BOX_ROW(row)); }

static GdkTexture* renderWidgets(GskRenderer* renderer, GskRenderNode* node, int width, int height) {
	graphene_rect_t bounds = GRAPHENE_RECT_INIT(0.0f, 0.0f, (float)width, (float)height);
	return gsk_renderer_render_texture(renderer, node, &bounds);
}

static void downloadWidgets(GdkTexture* texture, unsigned char* destination, size_t stride) {
	GdkTextureDownloader* downloader = gdk_texture_downloader_new(texture);
	gdk_texture_downloader_set_format(downloader, GDK_MEMORY_R8G8B8A8_PREMULTIPLIED);
	gdk_texture_downloader_download_into(downloader, destination, stride);
	gdk_texture_downloader_free(downloader);
}

static void onButtonClicked(GtkButton* button, gpointer data) {
	(void)button;
	push(data, BTRC_SHIM_EVENT_CONTROL_ACTIVATED);
}

/* A symbol is drawn in the colour of the text beside it, whatever the theme
 * and the button's state make that. */
static void onSymbolDraw(GtkDrawingArea* area, cairo_t* context, int width, int height, gpointer data) {
	BtrcShimControl* control = data;
	GdkRGBA color;
	(void)width;
	(void)height;
	gtk_widget_get_color(GTK_WIDGET(area), &color);
	gdk_cairo_set_source_rgba(context, &color);
	cairo_set_line_cap(context, CAIRO_LINE_CAP_ROUND);
	cairo_set_line_join(context, CAIRO_LINE_JOIN_ROUND);
	drawControlSymbol(context, (const SymbolShape*)(const void*)control->shapes->data, control->shapes->len);
}

static void connectButton(BtrcShimControl* control) {
	gtk_drawing_area_set_draw_func(GTK_DRAWING_AREA(control->symbol), onSymbolDraw, control, NULL);
	g_signal_connect(control->widget, "clicked", G_CALLBACK(onButtonClicked), control);
}

void btrcShimButtonSetSelected(BtrcShimControl* button, bool selected) {
	if (selected) { gtk_widget_set_state_flags(button->widget, GTK_STATE_FLAG_CHECKED, FALSE); }
	else { gtk_widget_unset_state_flags(button->widget, GTK_STATE_FLAG_CHECKED); }
	gtk_accessible_update_state(GTK_ACCESSIBLE(button->widget), GTK_ACCESSIBLE_STATE_PRESSED, selected ? GTK_ACCESSIBLE_TRISTATE_TRUE : GTK_ACCESSIBLE_TRISTATE_FALSE, -1);
}

static void wrapMode(GtkWidget* label, bool wrapping) {
	gtk_label_set_ellipsize(GTK_LABEL(label), wrapping ? PANGO_ELLIPSIZE_NONE : PANGO_ELLIPSIZE_END);
	gtk_label_set_wrap_mode(GTK_LABEL(label), PANGO_WRAP_WORD_CHAR);
}

static void justifyLabel(GtkWidget* label, int alignment) {
	static const GtkJustification justifications[] = {GTK_JUSTIFY_LEFT, GTK_JUSTIFY_CENTER, GTK_JUSTIFY_RIGHT};
	gtk_label_set_justify(GTK_LABEL(label), justifications[alignment]);
}

void btrcShimSpinnerSetColor(BtrcShimControl* spinner, bool custom, int red, int green, int blue, int alpha) {
	char* name = className(spinner);
	gtk_widget_add_css_class(spinner->widget, name);
	restyle(spinner, custom ? g_strdup_printf(".%s { color: rgba(%d, %d, %d, %.4f); }", name, colorChannel(red), colorChannel(green), colorChannel(blue), (double)colorChannel(alpha) / 255.0) : NULL);
	g_free(name);
}

static GtkWidget* newLevel(void) {
	GtkWidget* level = gtk_level_bar_new_for_interval(0.0, 1.0);
	gtk_level_bar_remove_offset_value(GTK_LEVEL_BAR(level), GTK_LEVEL_BAR_OFFSET_LOW);
	gtk_level_bar_remove_offset_value(GTK_LEVEL_BAR(level), GTK_LEVEL_BAR_OFFSET_HIGH);
	gtk_level_bar_remove_offset_value(GTK_LEVEL_BAR(level), GTK_LEVEL_BAR_OFFSET_FULL);
	gtk_widget_set_valign(level, GTK_ALIGN_CENTER);
	gtk_widget_set_can_target(level, FALSE);
	return level;
}

static void addSliderMark(GtkWidget* scale, double value) {
	gtk_scale_add_mark(GTK_SCALE(scale), value, GTK_POS_BOTTOM, NULL);
}

/* A slider shows the value it is given and never changes it itself: what a
 * person asks of it is queued, and BTRC's own model answers. */
static gboolean onSliderChange(GtkRange* range, GtkScrollType scroll, double value, gpointer data) {
	static const SliderSteps steps[] = {
		{ GTK_SCROLL_STEP_BACKWARD, GTK_SCROLL_STEP_FORWARD, GTK_SCROLL_PAGE_BACKWARD, GTK_SCROLL_PAGE_FORWARD },
		{ GTK_SCROLL_STEP_UP, GTK_SCROLL_STEP_DOWN, GTK_SCROLL_PAGE_UP, GTK_SCROLL_PAGE_DOWN },
		{ GTK_SCROLL_STEP_LEFT, GTK_SCROLL_STEP_RIGHT, GTK_SCROLL_PAGE_LEFT, GTK_SCROLL_PAGE_RIGHT }
	};
	(void)range;
	sliderChanged(data, scroll, GTK_SCROLL_START, GTK_SCROLL_END, steps, G_N_ELEMENTS(steps), value);
	return TRUE;
}

/* The press and release that bracket a drag, heard before the slider's own
 * gesture takes them. */
static gboolean onSliderButton(GtkEventControllerLegacy* controller, GdkEvent* event, gpointer data) {
	GdkEventType type = gdk_event_get_event_type(event);
	(void)controller;
	if ((type == GDK_BUTTON_PRESS || type == GDK_BUTTON_RELEASE) && gdk_button_event_get_button(event) == GDK_BUTTON_PRIMARY) { push(data, type == GDK_BUTTON_PRESS ? BTRC_SHIM_EVENT_CONTROL_SLIDER_PRESSED : BTRC_SHIM_EVENT_CONTROL_SLIDER_RELEASED); }
	return FALSE;
}

/* GTK ends a drag itself when Escape is pressed during it, and keeps the
 * key: it is heard here first, so the drag is known to have been given up. */
static gboolean onSliderKey(GtkEventControllerKey* controller, guint keyval, guint keycode, GdkModifierType state, gpointer data) {
	(void)controller;
	(void)keycode;
	(void)state;
	if (keyval == GDK_KEY_Escape) { push(data, BTRC_SHIM_EVENT_CONTROL_SLIDER_CANCELLED); }
	return FALSE;
}

static void connectSlider(BtrcShimControl* control) {
	GtkWidget* scale = control->widget;
	g_signal_connect(scale, "change-value", G_CALLBACK(onSliderChange), control);
	GtkEventController* buttons = gtk_event_controller_legacy_new();
	gtk_event_controller_set_propagation_phase(buttons, GTK_PHASE_CAPTURE);
	g_signal_connect(buttons, "event", G_CALLBACK(onSliderButton), control);
	gtk_widget_add_controller(scale, buttons);
	GtkEventController* keys = gtk_event_controller_key_new();
	gtk_event_controller_set_propagation_phase(keys, GTK_PHASE_CAPTURE);
	g_signal_connect(keys, "key-pressed", G_CALLBACK(onSliderKey), control);
	gtk_widget_add_controller(scale, keys);
}

static void restyleSlider(BtrcShimControl* slider) {
	char* name = className(slider);
	gtk_widget_add_css_class(slider->widget, name);
	GString* rule = g_string_new(NULL);
	if (slider->accented) {
		char* color = gdk_rgba_to_string(&slider->accent);
		g_string_append_printf(rule, "scale.%s highlight { background-color: %s; } scale.%s slider { background-color: %s; }", name, color, name, color);
		g_free(color);
	}
	if (slider->tracked) {
		char* color = gdk_rgba_to_string(&slider->track);
		g_string_append_printf(rule, "scale.%s trough { background-color: %s; }", name, color);
		g_free(color);
	}
	bool empty = rule->len == 0;
	char* text = g_string_free(rule, FALSE);
	if (empty) { g_clear_pointer(&text, g_free); }
	restyle(slider, text);
	g_free(name);
}

/* A select: a button that shows the chosen item and opens a list of them.
 * It never changes its own choice: opening, moving through the list,
 * choosing and closing are queued, and BTRC answers. */
static void onSelectShown(GtkWidget* popover, gpointer data) {
	(void)popover;
	showSelection(data);
}

static void onSelectClosed(GtkPopover* popover, gpointer data) {
	BtrcShimControl* control = data;
	(void)popover;
	int escaped = dismissSelection(&control->popupState);
	if (escaped >= 0) { pushData(control, BTRC_SHIM_EVENT_CONTROL_SELECT_DISMISSED, escaped); }
}

static gboolean onSelectKey(GtkEventControllerKey* controller, guint keyval, guint keycode, GdkModifierType state, gpointer data) {
	BtrcShimControl* control = data;
	(void)controller;
	(void)keycode;
	(void)state;
	if (keyval == GDK_KEY_Escape) { escapeSelection(&control->popupState); }
	return FALSE;
}

static void onSelectRowSelected(GtkListBox* list, GtkListBoxRow* row, gpointer data) {
	(void)list;
	previewSelection(data, row);
}

static void onSelectRowActivated(GtkListBox* list, GtkListBoxRow* row, gpointer data) {
	(void)list;
	chooseSelection(data, row);
}

/* The item under the pointer is the one a click would choose. */
static void onSelectRowEntered(GtkEventControllerMotion* controller, double x, double y, gpointer data) {
	GtkWidget* row = gtk_event_controller_get_widget(GTK_EVENT_CONTROLLER(controller));
	(void)x;
	(void)y;
	if (gtk_widget_get_sensitive(row)) { gtk_list_box_select_row(GTK_LIST_BOX(data), GTK_LIST_BOX_ROW(row)); }
}

static void connectSelect(BtrcShimControl* control) {
	g_signal_connect(control->list, "row-selected", G_CALLBACK(onSelectRowSelected), control);
	g_signal_connect(control->list, "row-activated", G_CALLBACK(onSelectRowActivated), control);
	g_signal_connect(control->popover, "show", G_CALLBACK(onSelectShown), control);
	g_signal_connect(control->popover, "closed", G_CALLBACK(onSelectClosed), control);
	GtkEventController* keys = gtk_event_controller_key_new();
	gtk_event_controller_set_propagation_phase(keys, GTK_PHASE_CAPTURE);
	g_signal_connect(keys, "key-pressed", G_CALLBACK(onSelectKey), control);
	gtk_widget_add_controller(control->popover, keys);
}

static void watchSelectRow(GtkWidget* row, GtkWidget* list) {
	GtkEventController* motion = gtk_event_controller_motion_new();
	g_signal_connect(motion, "enter", G_CALLBACK(onSelectRowEntered), list);
	gtk_widget_add_controller(row, motion);
}

static char* composeText(GtkWidget* widget, const char* text, const char* preedit) {
	const char* caret = g_utf8_offset_to_pointer(text, gtk_editable_get_position(GTK_EDITABLE(widget)));
	return g_strdup_printf("%.*s%s%s", (int)(caret - text), text, preedit, caret);
}

static void onTextChanged(GtkEditable* editable, gpointer data) {
	BtrcShimControl* control = data;
	(void)editable;
	if (!control->silent) { reportText(control); }
}

static void onTextPreedit(GtkText* text, const char* preedit, gpointer data) {
	(void)text;
	updatePreedit(data, preedit);
}

static void onTextActivate(GtkEntry* entry, gpointer data) {
	(void)entry;
	push(data, BTRC_SHIM_EVENT_CONTROL_TEXT_ACTIVATED);
}

/* Escape during a composition belongs to the input method, which gives the
 * composition up; otherwise it gives up the edit. */
static gboolean onTextKey(GtkEventControllerKey* controller, guint keyval, guint keycode, GdkModifierType state, gpointer data) {
	BtrcShimControl* control = data;
	(void)controller;
	(void)keycode;
	(void)state;
	if (keyval == GDK_KEY_Escape && !composing(control)) { push(control, BTRC_SHIM_EVENT_CONTROL_TEXT_ESCAPED); }
	return FALSE;
}

static void connectText(BtrcShimControl* control) {
	GtkWidget* entry = control->widget;
	g_signal_connect(entry, "changed", G_CALLBACK(onTextChanged), control);
	g_signal_connect(entry, "activate", G_CALLBACK(onTextActivate), control);
	g_signal_connect(gtk_editable_get_delegate(GTK_EDITABLE(entry)), "preedit-changed", G_CALLBACK(onTextPreedit), control);
	GtkEventController* keys = gtk_event_controller_key_new();
	gtk_event_controller_set_propagation_phase(keys, GTK_PHASE_CAPTURE);
	g_signal_connect(keys, "key-pressed", G_CALLBACK(onTextKey), control);
	gtk_widget_add_controller(entry, keys);
}

/* A picture, shown whole or cropped to a normalized sub-rectangle, undistorted. */
static void onPictureDraw(GtkDrawingArea* area, cairo_t* context, int width, int height, gpointer data) {
	BtrcShimControl* control = data;
	(void)area;
	PictureFit fit;
	if (control->pictureSurface == NULL || !fitPicture(&fit, &control->crop, control->pictureWidth, control->pictureHeight, width, height)) { return; }
	cairo_save(context);
	cairo_rectangle(context, fit.x, fit.y, fit.width, fit.height);
	cairo_clip(context);
	cairo_translate(context, fit.x, fit.y);
	cairo_scale(context, fit.scaleX, fit.scaleY);
	cairo_set_source_surface(context, control->pictureSurface, -fit.sourceX, -fit.sourceY);
	cairo_pattern_set_filter(cairo_get_source(context), CAIRO_FILTER_BILINEAR);
	cairo_paint(context);
	cairo_restore(context);
}

static cairo_surface_t* pictureSurface(int width, int height) {
	return cairo_image_surface_create(CAIRO_FORMAT_ARGB32, width, height);
}

void btrcShimPictureSetSourceRect(BtrcShimControl* picture, bool active, double x, double y, double width, double height) {
	if (btrcGtkControlClosed(picture)) { return; }
	if (updatePictureCrop(&picture->crop, active, x, y, width, height)) { gtk_widget_queue_draw(picture->widget); }
}

/* A fill: one colour in a rectangle with rounded corners, and a border
 * inside its edge. */
static void onFillDraw(GtkDrawingArea* area, cairo_t* context, int width, int height, gpointer data) {
	BtrcShimControl* control = data;
	(void)area;
	drawControlFill(context, width, height, &control->fill, control->radius, &control->border, control->borderWidth, control->border.alpha);
}

static void connectCanvas(BtrcShimControl* control, bool picture) {
	gtk_drawing_area_set_draw_func(GTK_DRAWING_AREA(control->widget), picture ? onPictureDraw : onFillDraw, control, NULL);
}

/* A scroll bar beside a view BTRC scrolls itself. It shows where the view
 * is in its document and reports where a person moves it to. */
static void onScrollbarChanged(GtkAdjustment* adjustment, gpointer data) {
	BtrcShimControl* control = data;
	scrollbarChanged(control, adjustment, gtk_orientable_get_orientation(GTK_ORIENTABLE(control->widget)) == GTK_ORIENTATION_VERTICAL);
}

static void connectScrollbar(BtrcShimControl* control, GtkAdjustment* adjustment) {
	g_signal_connect(adjustment, "value-changed", G_CALLBACK(onScrollbarChanged), control);
}

/* Native GtkSwitch (ShimControls.h). */
static void onSwitchActive(GObject* object, GParamSpec* spec, gpointer data) {
	(void)spec;
	switchChanged(data, gtk_switch_get_active(GTK_SWITCH(object)) != FALSE);
}

static void connectSwitch(BtrcShimControl* control) {
	g_signal_connect(control->widget, "notify::active", G_CALLBACK(onSwitchActive), control);
}

const BtrcShimSwitchFamily btrcGtkSwitchFamily = {
	.size = sizeof(BtrcShimSwitchFamily),
	.switchCreate = btrcShimSwitchCreate,
	.switchSet = btrcShimSwitchSet,
};

const BtrcShimPictureCropFamily btrcGtkPictureCropFamily = {
	.size = sizeof(BtrcShimPictureCropFamily),
	.pictureSetSourceRect = btrcShimPictureSetSourceRect,
};

/* Native linked GtkToggleButton group (ShimControls.h). */
static void onSegmentedToggled(GtkToggleButton* toggled, gpointer data) {
	segmentToggled(data, toggled);
}

static GtkWidget* newSegment(BtrcShimControl* control, const char* label, const char* symbol) {
	GtkWidget* button = gtk_toggle_button_new();
	/* Changing the icon borrows this label for the duration of the update. */
	g_object_set_data_full(G_OBJECT(button), "btrc-seg-label", g_strdup(controlText(label)), g_free);
	applyGtkSegmentContent(button, label, symbol);
	gtk_widget_set_size_request(button, -1, SEGMENT_HEIGHT);
	g_signal_connect(button, "toggled", G_CALLBACK(onSegmentedToggled), control);
	return button;
}

const BtrcShimSegmentedFamily btrcGtkSegmentedFamily = {
	.size = sizeof(BtrcShimSegmentedFamily),
	.segmentedCreate = btrcShimSegmentedCreate,
	.segmentedClear = btrcShimSegmentedClear,
	.segmentedAppend = btrcShimSegmentedAppend,
	.segmentedSetSelected = btrcShimSegmentedSetSelected,
	.segmentedSetSegmentIcon = btrcShimSegmentedSetSegmentIcon,
	.segmentedSetSegmentEnabled = btrcShimSegmentedSetSegmentEnabled,
};
