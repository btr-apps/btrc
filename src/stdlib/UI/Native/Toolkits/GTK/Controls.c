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

static void restyleLabel(GtkWidget* label, const BtrcShimControl* control);
static void restyleEntry(GtkWidget* widget, double size, bool bold);
static GtkWidget* rowLabel(GtkWidget* row);
static int naturalWidth(GtkWidget* widget);
static GdkTexture* renderWidgets(GskRenderer* renderer, GskRenderNode* node, int width, int height);
static void downloadWidgets(GdkTexture* texture, unsigned char* destination, size_t stride);
static void wrapMode(GtkWidget* label, bool wrapping);
static void justifyLabel(GtkWidget* label, int alignment);
static GtkWidget* newLevel(void);
static void addSliderMark(GtkWidget* scale, double value);
static char* composeText(GtkWidget* widget, const char* text, const char* preedit);
static cairo_surface_t* pictureSurface(int width, int height);
static GtkWidget* newSegment(BtrcShimControl* control, const char* label, const char* symbol);
static void applyGtkSegmentContent(GtkWidget* button, const char* label, const char* symbol);

struct SymbolShape;
static void appendControlShape(BtrcShimControl* button, const struct SymbolShape* shape);

#include "GtkWidgetPolicy.generated.h"

static void appendControlShape(BtrcShimControl* button, const SymbolShape* shape) {
	g_array_append_vals(button->shapes, shape, 1);
	gtk_widget_queue_draw(button->symbol);
}

static GdkRGBA rgbaOf(int red, int green, int blue, int alpha) {
	GdkRGBA color = {(float)colorChannel(red) / 255.0f, (float)colorChannel(green) / 255.0f,
	                 (float)colorChannel(blue) / 255.0f, (float)colorChannel(alpha) / 255.0f};
	return color;
}

static void onFocusEnter(GtkEventControllerFocus* controller, gpointer data) {
	(void)controller;
	BtrcShimControl* control = data;
	unsigned int event = focusTransition(&control->focused, true, false);
	if (event != 0) { push(control, event); }
}

static void onFocusLeave(GtkEventControllerFocus* controller, gpointer data) {
	(void)controller;
	BtrcShimControl* control = data;
	unsigned int event = focusTransition(&control->focused, false, false);
	if (event != 0) { push(control, event); }
}

/* A control a person can give the keyboard to says when it has it. */
static void reportFocus(BtrcShimControl* control) {
	GtkEventController* focus = gtk_event_controller_focus_new();
	g_signal_connect(focus, "enter", G_CALLBACK(onFocusEnter), control);
	g_signal_connect(focus, "leave", G_CALLBACK(onFocusLeave), control);
	gtk_widget_add_controller(control->widget, focus);
}

static void freeRecord(gpointer data) {
	BtrcShimControl* control = data;
	if (control->shapes != NULL) { g_array_unref(control->shapes); }
	if (control->pictureSurface != NULL) { cairo_surface_destroy(control->pictureSurface); }
	g_free(control->preedit);
	free(control);
}

GtkWidget* btrcGtkControlWidget(BtrcShimControl* control) { return control->widget; }

BtrcShimWindow* btrcGtkControlWindow(BtrcShimControl* control) { return control->window; }

void btrcGtkControlOnDestroy(BtrcShimControl* control, void (*release)(void* state), void* state) {
	control->release = release;
	control->state = state;
}

BtrcShimControl* btrcGtkControlNew(unsigned int id, GtkWidget* widget) {
	BtrcShimControl* control = calloc(1, sizeof *control);
	if (control == NULL) {
		g_object_ref_sink(widget);
		g_object_unref(widget);
		btrcGtkFail("out of memory");
		return NULL;
	}
	control->id = id;
	control->widget = widget;
	control->slot = g_object_ref_sink(btrcGtkSlotNew(widget));
	g_object_set_data(G_OBJECT(control->slot), "btrc-control", control);
	g_object_set_data_full(G_OBJECT(widget), "btrc-control-record", control, freeRecord);
	return control;
}

BtrcShimControl* btrcGtkControlNewPart(unsigned int id, GtkWidget* widget) {
	BtrcShimControl* control = calloc(1, sizeof *control);
	g_object_ref_sink(widget);
	if (control == NULL) {
		g_object_unref(widget);
		btrcGtkFail("out of memory");
		return NULL;
	}
	control->id = id;
	control->widget = widget;
	g_object_set_data_full(G_OBJECT(widget), "btrc-control-record", control, freeRecord);
	return control;
}

GtkWidget* btrcGtkControlSlot(BtrcShimControl* control) { return control->slot; }

/* The record moves to the new widget, which lives as long as it now. */
void btrcGtkControlReplaceWidget(BtrcShimControl* control, GtkWidget* widget) {
	GtkWidget* old = control->widget;
	/* A part holds its own reference. A placed control borrows its
	 * widget from the slot and must keep it alive through the swap. */
	if (control->slot == NULL) { g_object_ref_sink(widget); }
	else { g_object_ref(old); }
	g_object_steal_data(G_OBJECT(old), "btrc-control-record");
	control->widget = widget;
	g_object_set_data_full(G_OBJECT(widget), "btrc-control-record", control, freeRecord);
	if (control->slot != NULL) { btrcGtkSlotSetChild(control->slot, widget); }
	g_object_unref(old);
}

/* GTK's accessibility tree is the desktop's: AT-SPI reads the label. */
void btrcShimControlSetAccessibilityLabel(BtrcShimControl* control, const char* label) {
	if (!textPresent(label)) { gtk_accessible_reset_property(GTK_ACCESSIBLE(control->widget), GTK_ACCESSIBLE_PROPERTY_LABEL); }
	else { gtk_accessible_update_property(GTK_ACCESSIBLE(control->widget), GTK_ACCESSIBLE_PROPERTY_LABEL, label, -1); }
}

/* A label's look is attributes of its own text, the size in logical
 * points: they hold whatever the theme says and take effect at once. */
static void restyleLabel(GtkWidget* label, const BtrcShimControl* control) {
	PangoAttrList* attributes = pango_attr_list_new();
	if (control->fontSize > 0.0) { pango_attr_list_insert(attributes, pango_attr_size_new_absolute((int)(control->fontSize * (double)PANGO_SCALE + 0.5))); }
	if (control->fontBold) { pango_attr_list_insert(attributes, pango_attr_weight_new(PANGO_WEIGHT_BOLD)); }
	if (control->tabularDigits) { pango_attr_list_insert(attributes, pango_attr_font_features_new("tnum")); }
	if (control->colored) {
		pango_attr_list_insert(attributes, pango_attr_foreground_new((guint16)(control->color.red * 65535.0f), (guint16)(control->color.green * 65535.0f), (guint16)(control->color.blue * 65535.0f)));
		pango_attr_list_insert(attributes, pango_attr_foreground_alpha_new((guint16)(control->color.alpha * 65535.0f)));
	}
	gtk_label_set_attributes(GTK_LABEL(label), attributes);
	pango_attr_list_unref(attributes);
}

static GtkWidget* rowLabel(GtkWidget* row) { return gtk_list_box_row_get_child(GTK_LIST_BOX_ROW(row)); }

static void restyleEntry(GtkWidget* widget, double size, bool bold) {
	if (GTK_IS_ENTRY(widget)) {
		PangoAttrList* attributes = pango_attr_list_new();
		pango_attr_list_insert(attributes, pango_attr_size_new_absolute((int)(size * (double)PANGO_SCALE + 0.5)));
		if (bold) { pango_attr_list_insert(attributes, pango_attr_weight_new(PANGO_WEIGHT_BOLD)); }
		gtk_entry_set_attributes(GTK_ENTRY(widget), attributes);
		pango_attr_list_unref(attributes);
	}
}

static int natural(GtkWidget* widget, GtkOrientation orientation) {
	int size = 0;
	gtk_widget_measure(widget, orientation, -1, NULL, &size, NULL, NULL);
	return size;
}

static int naturalWidth(GtkWidget* widget) { return natural(widget, GTK_ORIENTATION_HORIZONTAL); }

int btrcShimControlNaturalWidth(BtrcShimControl* control) { return natural(control->widget, GTK_ORIENTATION_HORIZONTAL); }

int btrcShimControlNaturalHeight(BtrcShimControl* control) { return natural(control->widget, GTK_ORIENTATION_VERTICAL); }

int btrcShimControlNaturalHeightFor(BtrcShimControl* control, int width) {
	int size = 0;
	int minimum = 0;
	gtk_widget_measure(control->widget, GTK_ORIENTATION_HORIZONTAL, -1, &minimum, NULL, NULL, NULL);
	gtk_widget_measure(control->widget, GTK_ORIENTATION_VERTICAL, width < minimum ? minimum : width, NULL, &size, NULL, NULL);
	return size;
}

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

BtrcShimControl* btrcShimButtonCreate(unsigned int id, const char* title) {
	GtkWidget* button = gtk_button_new();
	BtrcShimControl* control = btrcGtkControlNew(id, button);
	if (control == NULL) { return NULL; }
	GtkWidget* content = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
	control->shapes = g_array_new(FALSE, FALSE, sizeof(SymbolShape));
	control->symbol = gtk_drawing_area_new();
	gtk_widget_set_valign(control->symbol, GTK_ALIGN_CENTER);
	gtk_widget_set_visible(control->symbol, FALSE);
	gtk_drawing_area_set_draw_func(GTK_DRAWING_AREA(control->symbol), onSymbolDraw, control, NULL);
	control->title = gtk_label_new(controlText(title));
	gtk_label_set_single_line_mode(GTK_LABEL(control->title), TRUE);
	gtk_label_set_ellipsize(GTK_LABEL(control->title), PANGO_ELLIPSIZE_END);
	gtk_widget_set_visible(control->title, textPresent(title));
	gtk_box_append(GTK_BOX(content), control->symbol);
	gtk_box_append(GTK_BOX(content), control->title);
	gtk_widget_set_halign(content, GTK_ALIGN_CENTER);
	gtk_button_set_child(GTK_BUTTON(button), content);
	g_signal_connect(button, "clicked", G_CALLBACK(onButtonClicked), control);
	reportFocus(control);
	return control;
}

void btrcShimButtonSetTitle(BtrcShimControl* button, const char* title) {
	gtk_label_set_text(GTK_LABEL(button->title), controlText(title));
	gtk_widget_set_visible(button->title, textPresent(title));
	btrcShimControlSetAccessibilityLabel(button, title);
}

void btrcShimButtonSetCentered(BtrcShimControl* button, bool centered) { gtk_widget_set_halign(gtk_button_get_child(GTK_BUTTON(button->widget)), centered ? GTK_ALIGN_CENTER : GTK_ALIGN_START); }

void btrcShimButtonSetSelected(BtrcShimControl* button, bool selected) {
	if (selected) { gtk_widget_set_state_flags(button->widget, GTK_STATE_FLAG_CHECKED, FALSE); }
	else { gtk_widget_unset_state_flags(button->widget, GTK_STATE_FLAG_CHECKED); }
	gtk_accessible_update_state(GTK_ACCESSIBLE(button->widget), GTK_ACCESSIBLE_STATE_PRESSED, selected ? GTK_ACCESSIBLE_TRISTATE_TRUE : GTK_ACCESSIBLE_TRISTATE_FALSE, -1);
}

/* Text a person reads and does not touch: the pointer passes through it to
 * whatever view is under it. */
BtrcShimControl* btrcShimLabelCreate(unsigned int id, const char* text) {
	GtkWidget* label = gtk_label_new(text);
	BtrcShimControl* control = btrcGtkControlNew(id, label);
	if (control == NULL) { return NULL; }
	control->title = label;
	gtk_label_set_xalign(GTK_LABEL(label), 0.0f);
	/* A line that does not fit ends in an ellipsis, so a label can be
	 * given less room than its text and asks for no more than that. */
	gtk_label_set_ellipsize(GTK_LABEL(label), PANGO_ELLIPSIZE_END);
	gtk_widget_set_can_target(label, FALSE);
	return control;
}

static void wrapMode(GtkWidget* label, bool wrapping) {
	gtk_label_set_ellipsize(GTK_LABEL(label), wrapping ? PANGO_ELLIPSIZE_NONE : PANGO_ELLIPSIZE_END);
	gtk_label_set_wrap_mode(GTK_LABEL(label), PANGO_WRAP_WORD_CHAR);
}

static void justifyLabel(GtkWidget* label, int alignment) {
	static const GtkJustification justifications[] = {GTK_JUSTIFY_LEFT, GTK_JUSTIFY_CENTER, GTK_JUSTIFY_RIGHT};
	gtk_label_set_justify(GTK_LABEL(label), justifications[alignment]);
}

void btrcShimLabelSetColor(BtrcShimControl* label, bool custom, int red, int green, int blue, int alpha) {
	label->colored = custom;
	label->color = rgbaOf(red, green, blue, alpha);
	restyleLabel(label->widget, label);
}

/* libadwaita's spinner, which spins while it is shown. */
BtrcShimControl* btrcShimSpinnerCreate(unsigned int id) {
	GtkWidget* spinner = adw_spinner_new();
	BtrcShimControl* control = btrcGtkControlNew(id, spinner);
	if (control == NULL) { return NULL; }
	gtk_widget_set_can_target(spinner, FALSE);
	gtk_widget_set_opacity(spinner, 0.0);
	return control;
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

BtrcShimControl* btrcShimSliderCreate(unsigned int id) {
	GtkWidget* scale = gtk_scale_new(GTK_ORIENTATION_HORIZONTAL, NULL);
	BtrcShimControl* control = btrcGtkControlNew(id, scale);
	if (control == NULL) { return NULL; }
	gtk_scale_set_draw_value(GTK_SCALE(scale), FALSE);
	g_signal_connect(scale, "change-value", G_CALLBACK(onSliderChange), control);
	GtkEventController* buttons = gtk_event_controller_legacy_new();
	gtk_event_controller_set_propagation_phase(buttons, GTK_PHASE_CAPTURE);
	g_signal_connect(buttons, "event", G_CALLBACK(onSliderButton), control);
	gtk_widget_add_controller(scale, buttons);
	GtkEventController* keys = gtk_event_controller_key_new();
	gtk_event_controller_set_propagation_phase(keys, GTK_PHASE_CAPTURE);
	g_signal_connect(keys, "key-pressed", G_CALLBACK(onSliderKey), control);
	gtk_widget_add_controller(scale, keys);
	reportFocus(control);
	return control;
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

void btrcShimSliderSetAccentColor(BtrcShimControl* slider, bool custom, int red, int green, int blue, int alpha) {
	slider->accented = custom;
	slider->accent = rgbaOf(red, green, blue, alpha);
	restyleSlider(slider);
}

void btrcShimSliderSetTrackColor(BtrcShimControl* slider, bool custom, int red, int green, int blue, int alpha) {
	slider->tracked = custom;
	slider->track = rgbaOf(red, green, blue, alpha);
	restyleSlider(slider);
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

BtrcShimControl* btrcShimSelectCreate(unsigned int id) {
	GtkWidget* button = gtk_menu_button_new();
	BtrcShimControl* control = btrcGtkControlNew(id, button);
	if (control == NULL) { return NULL; }
	GtkWidget* content = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
	control->title = gtk_label_new("");
	gtk_label_set_xalign(GTK_LABEL(control->title), 0.0f);
	gtk_label_set_ellipsize(GTK_LABEL(control->title), PANGO_ELLIPSIZE_END);
	gtk_widget_set_hexpand(control->title, TRUE);
	gtk_box_append(GTK_BOX(content), control->title);
	gtk_box_append(GTK_BOX(content), gtk_image_new_from_icon_name("pan-down-symbolic"));
	gtk_menu_button_set_child(GTK_MENU_BUTTON(button), content);
	control->list = gtk_list_box_new();
	gtk_list_box_set_selection_mode(GTK_LIST_BOX(control->list), GTK_SELECTION_BROWSE);
	gtk_list_box_set_activate_on_single_click(GTK_LIST_BOX(control->list), TRUE);
	g_signal_connect(control->list, "row-selected", G_CALLBACK(onSelectRowSelected), control);
	g_signal_connect(control->list, "row-activated", G_CALLBACK(onSelectRowActivated), control);
	control->popover = gtk_popover_new();
	gtk_popover_set_has_arrow(GTK_POPOVER(control->popover), FALSE);
	gtk_widget_add_css_class(control->popover, "menu");
	gtk_popover_set_child(GTK_POPOVER(control->popover), control->list);
	g_signal_connect(control->popover, "show", G_CALLBACK(onSelectShown), control);
	g_signal_connect(control->popover, "closed", G_CALLBACK(onSelectClosed), control);
	GtkEventController* keys = gtk_event_controller_key_new();
	gtk_event_controller_set_propagation_phase(keys, GTK_PHASE_CAPTURE);
	g_signal_connect(keys, "key-pressed", G_CALLBACK(onSelectKey), control);
	gtk_widget_add_controller(control->popover, keys);
	gtk_menu_button_set_popover(GTK_MENU_BUTTON(button), control->popover);
	reportFocus(control);
	return control;
}

void btrcShimSelectAppend(BtrcShimControl* select, const char* title, bool enabled) {
	GtkWidget* label = gtk_label_new(controlText(title));
	gtk_label_set_xalign(GTK_LABEL(label), 0.0f);
	restyleLabel(label, select);
	GtkWidget* row = gtk_list_box_row_new();
	gtk_list_box_row_set_child(GTK_LIST_BOX_ROW(row), label);
	gtk_list_box_row_set_activatable(GTK_LIST_BOX_ROW(row), enabled);
	gtk_list_box_row_set_selectable(GTK_LIST_BOX_ROW(row), enabled);
	gtk_widget_set_sensitive(row, enabled);
	GtkEventController* motion = gtk_event_controller_motion_new();
	g_signal_connect(motion, "enter", G_CALLBACK(onSelectRowEntered), select->list);
	gtk_widget_add_controller(row, motion);
	gtk_list_box_append(GTK_LIST_BOX(select->list), row);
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

BtrcShimControl* btrcShimTextCreate(unsigned int id, const char* text, const char* placeholder) {
	GtkWidget* entry = gtk_entry_new();
	BtrcShimControl* control = btrcGtkControlNew(id, entry);
	if (control == NULL) { return NULL; }
	gtk_editable_set_text(GTK_EDITABLE(entry), text);
	gtk_entry_set_placeholder_text(GTK_ENTRY(entry), placeholder);
	g_signal_connect(entry, "changed", G_CALLBACK(onTextChanged), control);
	g_signal_connect(entry, "activate", G_CALLBACK(onTextActivate), control);
	g_signal_connect(gtk_editable_get_delegate(GTK_EDITABLE(entry)), "preedit-changed", G_CALLBACK(onTextPreedit), control);
	GtkEventController* keys = gtk_event_controller_key_new();
	gtk_event_controller_set_propagation_phase(keys, GTK_PHASE_CAPTURE);
	g_signal_connect(keys, "key-pressed", G_CALLBACK(onTextKey), control);
	gtk_widget_add_controller(entry, keys);
	reportFocus(control);
	return control;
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

BtrcShimControl* btrcShimPictureCreate(unsigned int id) {
	GtkWidget* area = g_object_new(GTK_TYPE_DRAWING_AREA, "accessible-role", GTK_ACCESSIBLE_ROLE_IMG, NULL);
	BtrcShimControl* control = btrcGtkControlNew(id, area);
	if (control == NULL) { return NULL; }
	gtk_drawing_area_set_draw_func(GTK_DRAWING_AREA(area), onPictureDraw, control, NULL);
	gtk_widget_set_can_target(area, FALSE);
	return control;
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

BtrcShimControl* btrcShimFillCreate(unsigned int id) {
	GtkWidget* area = gtk_drawing_area_new();
	BtrcShimControl* control = btrcGtkControlNew(id, area);
	if (control == NULL) { return NULL; }
	gtk_drawing_area_set_draw_func(GTK_DRAWING_AREA(area), onFillDraw, control, NULL);
	gtk_widget_set_can_target(area, FALSE);
	return control;
}

void btrcShimFillSet(BtrcShimControl* fill, int red, int green, int blue, int alpha, double radius) {
	fill->fill = rgbaOf(red, green, blue, alpha);
	fill->radius = radius;
	gtk_widget_queue_draw(fill->widget);
}

void btrcShimFillSetBorder(BtrcShimControl* fill, int red, int green, int blue, int alpha, double width) {
	fill->border = rgbaOf(red, green, blue, alpha);
	fill->borderWidth = width;
	gtk_widget_queue_draw(fill->widget);
}

/* A scroll bar beside a view BTRC scrolls itself. It shows where the view
 * is in its document and reports where a person moves it to. */
static void onScrollbarChanged(GtkAdjustment* adjustment, gpointer data) {
	BtrcShimControl* control = data;
	scrollbarChanged(control, adjustment, gtk_orientable_get_orientation(GTK_ORIENTABLE(control->widget)) == GTK_ORIENTATION_VERTICAL);
}

BtrcShimControl* btrcShimScrollbarCreate(unsigned int id, bool vertical) {
	GtkAdjustment* adjustment = gtk_adjustment_new(0.0, 0.0, 0.0, 48.0, 48.0, 0.0);
	GtkWidget* bar = gtk_scrollbar_new(vertical ? GTK_ORIENTATION_VERTICAL : GTK_ORIENTATION_HORIZONTAL, adjustment);
	BtrcShimControl* control = btrcGtkControlNew(id, bar);
	if (control == NULL) { return NULL; }
	g_signal_connect(adjustment, "value-changed", G_CALLBACK(onScrollbarChanged), control);
	return control;
}

/* Native GtkSwitch (ShimControls.h). */
static void onSwitchActive(GObject* object, GParamSpec* spec, gpointer data) {
	(void)spec;
	BtrcShimControl* control = data;
	if (control->destroyed || control->silent) { return; }
	bool active = gtk_switch_get_active(GTK_SWITCH(object)) != FALSE;
	btrcGtkControlPushText(control, BTRC_SHIM_EVENT_CONTROL_ACTIVATED, active ? 1 : 0, NULL);
}

BtrcShimControl* btrcShimSwitchCreate(unsigned int id, bool on) {
	GtkWidget* sw = gtk_switch_new();
	gtk_switch_set_active(GTK_SWITCH(sw), on ? TRUE : FALSE);
	gtk_widget_set_halign(sw, GTK_ALIGN_START);
	gtk_widget_set_valign(sw, GTK_ALIGN_CENTER);
	BtrcShimControl* control = btrcGtkControlNew(id, sw);
	if (control == NULL) { return NULL; }
	reportFocus(control);
	g_signal_connect(sw, "notify::active", G_CALLBACK(onSwitchActive), control);
	return control;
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
static void applyGtkSegmentContent(GtkWidget* button, const char* label, const char* symbol) {
	const char* text = controlText(label);
	if (textPresent(symbol)) {
		GtkWidget* row = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 4);
		gtk_widget_set_halign(row, GTK_ALIGN_CENTER);
		GtkWidget* icon = gtk_image_new_from_icon_name(symbol);
		gtk_box_append(GTK_BOX(row), icon);
		if (textPresent(text)) {
			GtkWidget* lbl = gtk_label_new(text);
			gtk_box_append(GTK_BOX(row), lbl);
		}
		gtk_button_set_child(GTK_BUTTON(button), row);
	} else {
		gtk_button_set_label(GTK_BUTTON(button), text);
	}
}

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

BtrcShimControl* btrcShimSegmentedCreate(unsigned int id) {
	GtkWidget* box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
	gtk_widget_add_css_class(box, "linked");
	gtk_box_set_homogeneous(GTK_BOX(box), TRUE);
	gtk_widget_set_size_request(box, -1, SEGMENT_HEIGHT);
	BtrcShimControl* control = btrcGtkControlNew(id, box);
	if (control == NULL) { return NULL; }
	reportFocus(control);
	return control;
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
