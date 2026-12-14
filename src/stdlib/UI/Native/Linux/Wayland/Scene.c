/* Ordered placements share the window's coordinate system with pointer
 * input, captures and GPU children. A hole clears all earlier placements
 * in that rectangle and exposes the underlying GPU scene. */
#include "../../Shim/ShimBuiltinNames.h"
#include "ButtonHost.h"
#include "Accessibility.h"
#include "Client.h"
#include "Slider.h"
#include "Tooltip.h"
#include "Label.h"
#include "TextField.h"
#include "Select.h"
#include "Drawn.h"
#include "../../EmbeddedWebHost/BtrcEmbeddedWebHost.h"
#include <linux/input-event-codes.h>
#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

/* Words of RGBA bytes are read in the byte order the target has. */
#if defined(__BYTE_ORDER__) && defined(__ORDER_LITTLE_ENDIAN__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
#define SCENE_LITTLE_ENDIAN 1
#else
#define SCENE_LITTLE_ENDIAN 0
#endif

/* fmax and fmin, inline: the drawing below runs them per sample, and its
 * values are never NaN. */
static inline double larger(double a, double b) { return a > b ? a : b; }
static inline double smaller(double a, double b) { return a < b ? a : b; }

enum ControlType { FILL, PICTURE, LEVEL, SPINNER, SCROLLBAR, BUTTON, SLIDER, LABEL, TEXT_FIELD, SELECT_MENU, EXTERNAL, DRAWN, MATERIAL };
enum { LEVEL_HEIGHT = 11, SPINNER_SIZE = 16, FRAME_MS = 70, FRAME_INTERVAL_MS = 8 };
static bool darkTheme = true;
static const BtrcEmbeddedWebSnapshots *webSnapshots;

void btrcEmbeddedWebRegisterSnapshots(const BtrcEmbeddedWebSnapshots *snapshots) {
    if (!webSnapshots && snapshots && snapshots->methods && snapshots->borrow) { webSnapshots = snapshots; }
}

static unsigned long long accessibilityRevision = 1;
void btrcWaylandAccessibilityChanged(void) { ++accessibilityRevision; }
unsigned long long btrcWaylandAccessibilityRevision(void) { return accessibilityRevision; }
struct BtrcShimControl {
    enum ControlType type;
    unsigned id;
    unsigned refs;
    bool closed, enabled;
    char *tooltip;
    char *accessibleLabel;
    BtrcWaylandButton *button;
    BtrcWaylandLabel *label;
    BtrcWaylandTextField *field;
    BtrcWaylandSelect *select;
    const BtrcWaylandButtonMethods *buttonMethods;
    unsigned char color[4];
    double radius;
    unsigned char borderColor[4];
    double borderWidth;
    double warning, critical, value;
    BtrcWaylandSlider slider;
    bool running, vertical;
    bool hasSpinnerColor;
    unsigned char spinnerColor[4];
    double viewport, content;
    unsigned char *image;
    size_t stride;
    void *imageOwner;
    void (*releaseImage)(void *);
    enum BtrcWaylandPixelLayout layout;
    int width;
    int height;
    bool cropActive;
    double cropX, cropY, cropW, cropH;
    void *externalState;
    const BtrcShimExternalMethods *externalMethods;
    BtrcShimWindow *externalWindow;
    int externalX, externalY, externalWidth, externalHeight;
    double externalScale;
    bool externalVisible;
    void *drawnState;
    const BtrcWaylandDrawnMethods *drawnMethods;
    BtrcWaylandPictureCapture capture;
    void *captureOwner;
};

static bool pixelSize(int width, int height, size_t *size) {
    if (width <= 0 || height <= 0 || width > INT_MAX / 4 / height) { return false; }
    *size = (size_t)width * height * 4;
    return true;
}

static void hideExternal(BtrcShimControl *control) {
    if (!control || control->type != EXTERNAL) { return; }
    bool wasVisible = control->externalVisible;
    double scale = control->externalScale > 0 ? control->externalScale : 1.0;
    control->externalVisible = false;
    control->externalWindow = NULL;
    if (wasVisible && control->externalMethods && control->externalMethods->place) {
        control->externalMethods->place(control->externalState, 0, 0, 0, 0, false, scale);
    }
}

static void release(BtrcShimControl *control) {
    if (control && !--control->refs) {
        if (control->button) { control->buttonMethods->destroy(control->button); }
        if (control->field) { btrcWaylandFieldDestroy(control->field); }
        free(control->tooltip);
        free(control->accessibleLabel);
        if (control->label) { btrcWaylandLabelDestroy(control->label); }
        if (control->select) { btrcWaylandSelectDestroy(control->select); }
        if (control->externalMethods && control->externalMethods->destroy) {
            control->externalMethods->destroy(control->externalState);
        }
        if (control->releaseImage) { control->releaseImage(control->imageOwner); }
        else { free(control->image); }
        if (control->drawnMethods) { control->drawnMethods->destroy(control->drawnState); }
        /* Another control may take this address: forget its painted state. */
        for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
            if (w->paintedFocused == control) { w->paintedFocused = NULL; }
            if (w->paintedHovered == control) { w->paintedHovered = NULL; }
            if (w->paintedPressed == control) { w->paintedPressed = NULL; }
        }
        free(control);
    }
}

static void clearPlacements(BtrcWaylandPlacements *list) {
    for (size_t i = 0; i < list->count; i++) { release(list->items[i].control); }
    list->count = 0;
}

void btrcWaylandSceneClose(BtrcShimWindow *window) {
    btrcWaylandDismissMenu(window,false);
    btrcWaylandSelectClose(window->menu, false, false);
    btrcWaylandAccessibilityChanged();
    for (size_t i = 0; i < window->visible.count; i++) {
        BtrcShimControl *c = window->visible.items[i].control;
        if (c && c->type == EXTERNAL && c->externalWindow == window) { hideExternal(c); }
    }
    clearPlacements(&window->visible);
    clearPlacements(&window->pending);
    free(window->visible.items);
    free(window->pending.items);
    free(window->background);
    /* The frame is the native window's own pixels. */
    free(window->layer);
    window->frame = NULL;
    window->layer = NULL;
}

static int bound(double position, double scale, int maximum);

static void damagePixels(BtrcShimWindow *w, int left, int top, int right, int bottom) {
    w->sceneDirty = true;
    btrcWaylandDamageAdd(&w->damage, left, top, right, bottom);
}

void btrcWaylandSceneDamageAll(BtrcShimWindow *window) {
    window->damageAll = true;
    window->sceneDirty = true;
}

/* A placement paints at most the pixels whose centers lie in its frame and
 * clip. One more pixel on each side keeps rounding at the edges inside. */
static bool placementPixels(const BtrcWaylandPlacement *p, double scale, int width, int height, BtrcWaylandPixelRect *pixels) {
    if (p->control && p->control->type == PICTURE && !p->control->image) { return false; }
    double left = larger(p->frame.x, p->clip.x), top = larger(p->frame.y, p->clip.y);
    double right = smaller(p->frame.x + p->frame.width, p->clip.x + p->clip.width);
    double bottom = smaller(p->frame.y + p->frame.height, p->clip.y + p->clip.height);
    if (!(right > left && bottom > top && p->frame.width > 0 && p->frame.height > 0)) { return false; }
    int x0 = bound(left, scale, width) - 1, y0 = bound(top, scale, height) - 1;
    int x1 = bound(right, scale, width) + 1, y1 = bound(bottom, scale, height) + 1;
    *pixels = (BtrcWaylandPixelRect){x0 < 0 ? 0 : x0, y0 < 0 ? 0 : y0, x1 > width ? width : x1, y1 > height ? height : y1};
    return pixels->left < pixels->right && pixels->top < pixels->bottom;
}

static void damagePlacement(BtrcShimWindow *w, const BtrcWaylandPlacement *p) {
    double scale = btrcWaylandWindowPixelDensity(w->native);
    BtrcWaylandPixelRect r;
    if (placementPixels(p, scale, btrcWaylandWindowPixelWidth(w->native), btrcWaylandWindowPixelHeight(w->native), &r)) {
        damagePixels(w, r.left, r.top, r.right, r.bottom);
    }
}

static void damageControl(BtrcShimWindow *w, const BtrcShimControl *control) {
    if (!control) { return; }
    for (size_t i = 0; i < w->visible.count; i++) {
        if (w->visible.items[i].control == control) { damagePlacement(w, &w->visible.items[i]); }
    }
}

void btrcWaylandSceneDamageControl(BtrcShimWindow *window, unsigned id) {
    for (size_t i = 0; i < window->visible.count; i++) {
        const BtrcShimControl *c = window->visible.items[i].control;
        if (c && c->id == id) { damagePlacement(window, &window->visible.items[i]); }
    }
    window->sceneDirty = true;
}

void btrcWaylandControlDamaged(BtrcShimControl *control) {
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) { damageControl(w, control); }
}

void btrcWaylandControlChanged(BtrcShimControl *control) {
    btrcWaylandAccessibilityChanged();
    btrcWaylandControlDamaged(control);
}

static BtrcShimControl *createControl(enum ControlType type, unsigned id) {
    BtrcShimControl *control = calloc(1, sizeof(*control));
    if (control) { control->type = type; control->id = id; control->refs = 1; control->enabled = true; }
    return control;
}

static const BtrcWaylandPlacement *inputTarget(BtrcShimWindow *window, double x, double y);

static void dismissTooltip(BtrcShimWindow *w) {
    if (!w->tooltipTarget) { return; }
    w->tooltipTarget = NULL;
    w->tooltipAt = 0;
    btrcWaylandWindowClosePopup(w->native);
}

static void hoverTooltip(BtrcShimWindow *w, BtrcShimControl *control, double x, double y) {
    if (!control || !control->tooltip || w->pressed || w->rangeDrag) { dismissTooltip(w); return; }
    if (w->tooltipTarget != control) {
        dismissTooltip(w);
        w->tooltipTarget = control;
        w->tooltipAt = btrcWaylandMilliseconds() + 500;
    } else if (w->tooltipAt && (fabs(w->tooltipX-x) > 4 || fabs(w->tooltipY-y) > 4)) {
        w->tooltipAt = btrcWaylandMilliseconds() + 500;
    }
    w->tooltipX = x;
    w->tooltipY = y;
}

void btrcShimControlSetToolTip(BtrcShimControl *control, const char *text) {
    if (!control || control->closed) { return; }
    if (control->tooltip && text && !strcmp(control->tooltip, text)) { return; }
    char *copy = NULL;
    if (text && *text) {
        copy = malloc(strlen(text) + 1);
        if (!copy) { return; }
        strcpy(copy, text);
    }
    free(control->tooltip);
    control->tooltip = copy;
    btrcWaylandAccessibilityChanged();
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
        if (w->tooltipTarget == control) {
            dismissTooltip(w);
            hoverTooltip(w, control, w->tooltipX, w->tooltipY);
        }
    }
}

void btrcShimControlSetAccessibilityLabel(BtrcShimControl *control, const char *label) {
    if (!control || control->closed) { return; }
    if (control->accessibleLabel && label && !strcmp(control->accessibleLabel, label)) { return; }
    char *copy = NULL;
    if (label && *label) {
        copy = malloc(strlen(label) + 1);
        if (!copy) { return; }
        strcpy(copy, label);
    }
    free(control->accessibleLabel);
    control->accessibleLabel = copy;
    btrcWaylandAccessibilityChanged();
}

static bool setFocus(BtrcShimWindow *w, BtrcShimControl *c);

void btrcShimControlFocus(BtrcShimControl *control) {
    if (!control || control->closed || !control->enabled) { return; }
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
        for (size_t i = 0; i < w->visible.count; i++) {
            if (w->visible.items[i].control == control) {
                (void)setFocus(w, control);
                return;
            }
        }
    }
}

void btrcShimControlDestroy(BtrcShimControl *control) {
    if (control && !control->closed) {
        control->closed = true;
        btrcWaylandSelectClose(control->select, false, false);
        hideExternal(control);
        for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
            if (w->focused == control) {
                if (control->type == EXTERNAL && control->externalMethods && control->externalMethods->focus) {
                    control->externalMethods->focus(control->externalState, false);
                }
                w->focused = NULL;
            }
            if (w->hovered == control) { w->hovered = NULL; }
            if (w->tooltipTarget == control) { dismissTooltip(w); }
            if (w->pressed == control) { w->pressed = NULL; w->pressKey = 0; }
            if (w->rangeDrag == control) { w->rangeDrag = NULL; }
        }
        btrcWaylandControlChanged(control);
        release(control);
    }
}

BtrcShimControl *btrcShimExternalCreate(unsigned int id, void *state, const BtrcShimExternalMethods *methods) {
    BtrcShimControl *control = createControl(EXTERNAL, id);
    if (!control) { return NULL; }
    control->externalState = state;
    control->externalMethods = methods;
    return control;
}

void *btrcShimExternalState(BtrcShimControl *control) {
    return control && control->type == EXTERNAL && !control->closed ? control->externalState : NULL;
}

void btrcShimExternalMarkDirty(BtrcShimControl *control) {
    if (control && !control->closed) { btrcWaylandControlChanged(control); }
}

void btrcShimExternalPushText(BtrcShimControl *control, unsigned int type, int data, const char *text) {
    if (!control || control->closed || control->type != EXTERNAL) { return; }
    BtrcShimWindow *w = control->externalWindow;
    if (!w) {
        BtrcShimWindow *first = btrcWaylandPlatformWindows();
        if (first && !first->next) { w = first; }
    }
    if (!w) { return; }
    BtrcShimEvent event = {
        .type = type,
        .window = btrcShimWindowId(w),
        .control = control->id,
        .data1 = data,
        .text = text,
    };
    btrcWaylandQueueEvent(w->native->display, event);
    btrcWaylandDisplayWake(w->native->display);
}

/* This toolkit draws every control itself and shows no GTK widget. */
bool btrcShimExternalAdoptWidget(BtrcShimControl *control, void *widget) {
    (void)control;
    (void)widget;
    return false;
}

BtrcShimControl *btrcWaylandAdoptDrawn(unsigned id, void *state, const BtrcWaylandDrawnMethods *methods) {
    BtrcShimControl *control = createControl(DRAWN, id);
    if (!control) { methods->destroy(state); return NULL; }
    control->drawnState = state;
    control->drawnMethods = methods;
    return control;
}

void *btrcWaylandDrawnState(BtrcShimControl *control) {
    return control && control->type == DRAWN && !control->closed ? control->drawnState : NULL;
}

BtrcShimControl *btrcWaylandAdoptButton(unsigned id, BtrcWaylandButton *state, const BtrcWaylandButtonMethods *methods) {
    BtrcShimControl *control = createControl(BUTTON, id);
    if (!control) { methods->destroy(state); return NULL; }
    control->button = state;
    control->buttonMethods = methods;
    return control;
}

BtrcWaylandButton *btrcWaylandButtonState(BtrcShimControl *control) { return control->button; }

BtrcShimControl *btrcWaylandAdoptLabel(unsigned id, BtrcWaylandLabel *state) {
    BtrcShimControl *control = createControl(LABEL, id);
    if (!control) { btrcWaylandLabelDestroy(state); return NULL; }
    control->label = state;
    return control;
}

BtrcWaylandLabel *btrcWaylandLabelState(BtrcShimControl *control) { return control ? control->label : NULL; }

BtrcShimControl *btrcWaylandAdoptTextField(unsigned id, BtrcWaylandTextField *field) {
    BtrcShimControl *control = createControl(TEXT_FIELD, id);
    if (!control) { btrcWaylandFieldDestroy(field); return NULL; }
    control->field = field;
    return control;
}

BtrcWaylandTextField *btrcWaylandFieldState(BtrcShimControl *control) { return control ? control->field : NULL; }

BtrcShimControl *btrcWaylandAdoptSelect(unsigned id, BtrcWaylandSelect *state) {
    BtrcShimControl *control = createControl(SELECT_MENU, id);
    if (!control) { btrcWaylandSelectDestroy(state); return NULL; }
    control->select = state;
    return control;
}

BtrcWaylandSelect *btrcWaylandSelectState(BtrcShimControl *control) { return control ? control->select : NULL; }

void btrcShimControlSetEnabled(BtrcShimControl *control, bool enabled) {
    if (control->enabled == enabled) { return; }
    control->enabled = enabled;
    if (!enabled) {
        btrcWaylandSelectClose(control->select, true, false);
        for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
            if (w->focused == control) {
                w->focused = NULL;
                btrcWaylandQueueEvent(w->native->display, (BtrcShimEvent){.type = BTRC_SHIM_EVENT_CONTROL_FOCUS_LOST,
                    .window = btrcShimWindowId(w), .control = control->id});
            }
            if (w->hovered == control) { w->hovered = NULL; }
            if (w->tooltipTarget == control) { dismissTooltip(w); }
            if (w->pressed == control) { w->pressed = NULL; w->pressKey = 0; }
            if (w->rangeDrag == control) { w->rangeDrag = NULL; }
        }
    }
    btrcWaylandControlChanged(control);
}

void btrcShimControlSetFont(BtrcShimControl *control, double size, bool bold) {
    if (control->field) {
        btrcWaylandFieldSetFont(control->field, size);
        btrcWaylandControlChanged(control);
    } else if (control->select) {
        btrcWaylandSelectFont(control->select, size, bold);
        btrcWaylandControlChanged(control);
    } else if (control->label) {
        btrcWaylandLabelSetFont(control->label, size, bold);
        btrcWaylandControlChanged(control);
    } else if (control->button) {
        control->buttonMethods->setFont(control->button, size, bold);
        btrcWaylandControlChanged(control);
    }
}

bool btrcWaylandSceneDark(void) { return darkTheme; }

bool btrcWaylandWindowDark(const BtrcShimWindow *window) {
    return window && window->hasCustomAppearance ? window->darkAppearance : darkTheme;
}

void btrcShimSetDarkAppearance(bool dark) {
    if (darkTheme == dark) { return; }
    darkTheme = dark;
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) { w->sceneDirty = true; }
}

void btrcShimWindowSetDarkAppearance(BtrcShimWindow *window, bool dark) {
    if (!window) { return; }
    if (window->hasCustomAppearance && window->darkAppearance == dark) { return; }
    window->hasCustomAppearance = true;
    window->darkAppearance = dark;
    window->sceneDirty = true;
}

void btrcShimWindowInheritAppearance(BtrcShimWindow *window) {
    if (!window || !window->hasCustomAppearance) { return; }
    window->hasCustomAppearance = false;
    window->sceneDirty = true;
}

BtrcShimControl *btrcShimLevelCreate(unsigned id, double warning, double critical) {
    BtrcShimControl *c = createControl(LEVEL, id);
    if (c) { c->warning = warning; c->critical = critical; }
    return c;
}

void btrcShimLevelSetValue(BtrcShimControl *c, double value) {
    if (c->value == value) { return; }
    c->value = value;
    btrcWaylandControlChanged(c);
}

BtrcShimControl *btrcShimSpinnerCreate(unsigned id) { return createControl(SPINNER, id); }

void btrcShimSpinnerSetRunning(BtrcShimControl *spinner, bool running) {
    if (spinner->running == running) { return; }
    spinner->running = running;
    btrcWaylandControlChanged(spinner);
}

void btrcShimSpinnerSetColor(BtrcShimControl *spinner, bool custom, int red, int green, int blue, int alpha) {
    if (!spinner || spinner->type != SPINNER) { return; }
    spinner->hasSpinnerColor = custom;
    if (custom) {
        spinner->spinnerColor[0] = (unsigned char)red;
        spinner->spinnerColor[1] = (unsigned char)green;
        spinner->spinnerColor[2] = (unsigned char)blue;
        spinner->spinnerColor[3] = (unsigned char)alpha;
    }
    btrcWaylandControlChanged(spinner);
}

int btrcShimControlNaturalWidth(BtrcShimControl *c) {
    if (c->field) { return btrcWaylandFieldMeasure(c->field, true); }
    if (c->select) { return btrcShimSelectNaturalWidth(c); }
    if (c->button) { return c->buttonMethods->measure(c->button, true, -1); }
    if (c->label) { return btrcWaylandLabelMeasure(c->label, true, -1); }
    if (c->type == SPINNER) { return SPINNER_SIZE; }
    if (c->type == LEVEL) { return 2; }
    if (c->type == SLIDER) { return btrcWaylandSliderMarked(&c->slider) ? 35 : 34; }
    if (c->type == SCROLLBAR) { return c->vertical ? 14 : 46; }
    return c->width;
}

int btrcShimControlNaturalHeight(BtrcShimControl *c) {
    if (c->field) { return btrcWaylandFieldMeasure(c->field, false); }
    if (c->select) { return btrcWaylandSelectHeight(c->select); }
    if (c->button) { return c->buttonMethods->measure(c->button, false, -1); }
    if (c->label) { return btrcWaylandLabelMeasure(c->label, false, -1); }
    if (c->type == SPINNER) { return SPINNER_SIZE; }
    if (c->type == LEVEL) { return LEVEL_HEIGHT; }
    if (c->type == SLIDER) { return btrcWaylandSliderMarked(&c->slider) ? 40 : 34; }
    if (c->type == SCROLLBAR) { return c->vertical ? 46 : 14; }
    return c->height;
}

int btrcShimControlNaturalHeightFor(BtrcShimControl *c, int width) {
    if (c->button) { return c->buttonMethods->measure(c->button, false, width); }
    if (c->label) { return btrcWaylandLabelMeasure(c->label, false, width); }
    if (c->type == PICTURE && c->width > 0 && width > 0 && width < c->width) {
        return (int)ceil((double)c->height * width / c->width);
    }
    return btrcShimControlNaturalHeight(c);
}

BtrcShimControl *btrcShimSliderCreate(unsigned id) { return createControl(SLIDER, id); }

void btrcShimSliderSet(BtrcShimControl *control, double minimum, double maximum, double step, double value) {
    BtrcWaylandSlider *slider = &control->slider;
    if (slider->minimum == minimum && slider->maximum == maximum && slider->step == step && slider->value == value) { return; }
    slider->minimum = minimum;
    slider->maximum = maximum;
    slider->step = step;
    slider->value = value;
    btrcWaylandControlChanged(control);
}

void btrcShimSliderSetAccentColor(BtrcShimControl *control, bool custom, int red, int green, int blue, int alpha) {
    if (!control || control->type != SLIDER) { return; }
    const unsigned char color[4] = {(unsigned char)red, (unsigned char)green, (unsigned char)blue, (unsigned char)alpha};
    if (control->slider.hasAccent == custom && (!custom || !memcmp(control->slider.accent, color, 4))) { return; }
    control->slider.hasAccent = custom;
    if (custom) {
        memcpy(control->slider.accent, color, 4);
    }
    btrcWaylandControlDamaged(control);
}

void btrcShimSliderSetTrackColor(BtrcShimControl *control, bool custom, int red, int green, int blue, int alpha) {
    if (!control || control->type != SLIDER) { return; }
    const unsigned char color[4] = {(unsigned char)red, (unsigned char)green, (unsigned char)blue, (unsigned char)alpha};
    if (control->slider.hasTrack == custom && (!custom || !memcmp(control->slider.track, color, 4))) { return; }
    control->slider.hasTrack = custom;
    if (custom) {
        memcpy(control->slider.track, color, 4);
    }
    btrcWaylandControlDamaged(control);
}

BtrcShimControl *btrcShimScrollbarCreate(unsigned id, bool vertical) {
    BtrcShimControl *bar = createControl(SCROLLBAR, id);
    if (bar) { bar->vertical = vertical; }
    return bar;
}

void btrcShimScrollbarSet(BtrcShimControl *bar, double offset, double viewport, double content) {
    double page = larger(0, smaller(viewport, content));
    double value = larger(0, smaller(offset, content - page));
    if (bar->value == value && bar->viewport == page && bar->content == content) { return; }
    bar->value = value;
    bar->viewport = page;
    bar->content = content;
    btrcWaylandControlChanged(bar);
}

BtrcShimControl *btrcShimFillCreate(unsigned id) { return createControl(FILL, id); }

/* A material (Material.c): nothing is drawn for it, and the compositor blurs
 * what is behind the window in its rectangle, rounded by `radius`. */
BtrcShimControl *btrcWaylandMaterialCreate(unsigned id) { return createControl(MATERIAL, id); }

void btrcWaylandMaterialSetRadius(BtrcShimControl *material, double radius) {
    double clamped = radius > 0 ? radius : 0;
    if (material->radius == clamped) { return; }
    material->radius = clamped;
    btrcWaylandControlDamaged(material);
}

/* The rectangles of the window's content, in whole points, that the
 * materials it shows now cover: one per row of a rounded corner and one for
 * the straight middle, so the blur follows the corners to the point. Four
 * numbers each; the caller frees the list. */
static int *materialRegion(const BtrcShimWindow *w, size_t *count) {
    size_t capacity = 0, used = 0;
    int *rectangles = NULL;
    *count = 0;
    for (size_t i = 0; i < w->visible.count; i++) {
        const BtrcWaylandPlacement *p = &w->visible.items[i];
        const BtrcShimControl *c = p->control;
        if (!c || c->closed || c->type != MATERIAL) { continue; }
        double left = fmax(p->frame.x, p->clip.x), top = fmax(p->frame.y, p->clip.y);
        double right = fmin(p->frame.x + p->frame.width, p->clip.x + p->clip.width);
        double bottom = fmin(p->frame.y + p->frame.height, p->clip.y + p->clip.height);
        int x0 = (int)ceil(left), y0 = (int)ceil(top), x1 = (int)floor(right), y1 = (int)floor(bottom);
        if (x1 <= x0 || y1 <= y0) { continue; }
        int radius = (int)floor(fmin(c->radius, fmin(p->frame.width, p->frame.height) / 2));
        if (radius > 256) { radius = 256; }
        size_t needed = used + 4 * ((size_t)y1 - (size_t)y0 < 2 * (size_t)radius + 1 ? (size_t)y1 - (size_t)y0 : 2 * (size_t)radius + 1);
        if (needed > capacity) {
            size_t grown = needed * 2;
            int *more = realloc(rectangles, grown * sizeof *more);
            if (!more) { free(rectangles); return NULL; }
            rectangles = more;
            capacity = grown;
        }
        /* Rows within a radius of the frame's top or bottom are inset where
         * its rounded corner is; the rows between are one rectangle. */
        int frameLeft = (int)ceil(p->frame.x), frameRight = (int)floor(p->frame.x + p->frame.width);
        int frameTop = (int)ceil(p->frame.y), frameBottom = (int)floor(p->frame.y + p->frame.height);
        int middleTop = frameTop + radius > y0 ? frameTop + radius : y0;
        int middleBottom = frameBottom - radius < y1 ? frameBottom - radius : y1;
        for (int y = y0; y < y1; y++) {
            if (y >= middleTop && y < middleBottom) { continue; }
            int edge = y < middleTop ? y - frameTop : frameBottom - 1 - y;
            double dy = radius - edge - 0.5;
            int inset = (int)ceil(radius - sqrt(fmax(0.0, (double)radius * radius - dy * dy)));
            int rowLeft = frameLeft + inset > x0 ? frameLeft + inset : x0;
            int rowRight = frameRight - inset < x1 ? frameRight - inset : x1;
            if (rowRight <= rowLeft) { continue; }
            int *r = rectangles + used;
            r[0] = rowLeft; r[1] = y; r[2] = rowRight - rowLeft; r[3] = 1;
            used += 4;
        }
        if (middleBottom > middleTop) {
            int *r = rectangles + used;
            r[0] = x0; r[1] = middleTop; r[2] = x1 - x0; r[3] = middleBottom - middleTop;
            used += 4;
        }
    }
    *count = used / 4;
    return rectangles;
}

void btrcShimFillSet(BtrcShimControl *fill, int red, int green, int blue, int alpha, double radius) {
    const unsigned char color[4] = {(unsigned char)red, (unsigned char)green, (unsigned char)blue, (unsigned char)alpha};
    if (!memcmp(fill->color, color, 4) && fill->radius == radius) { return; }
    fill->color[0] = (unsigned char)red;
    fill->color[1] = (unsigned char)green;
    fill->color[2] = (unsigned char)blue;
    fill->color[3] = (unsigned char)alpha;
    fill->radius = radius;
    btrcWaylandControlDamaged(fill);
}

void btrcShimFillSetBorder(BtrcShimControl *fill, int red, int green, int blue, int alpha, double width) {
    if (!fill) { return; }
    const unsigned char color[4] = {(unsigned char)red, (unsigned char)green, (unsigned char)blue, (unsigned char)alpha};
    if (!memcmp(fill->borderColor, color, 4) && fill->borderWidth == (width > 0.0 ? width : 0.0)) { return; }
    fill->borderColor[0] = (unsigned char)red;
    fill->borderColor[1] = (unsigned char)green;
    fill->borderColor[2] = (unsigned char)blue;
    fill->borderColor[3] = (unsigned char)alpha;
    fill->borderWidth = width > 0.0 ? width : 0.0;
    btrcWaylandControlDamaged(fill);
}

BtrcShimControl *btrcShimPictureCreate(unsigned id) { return createControl(PICTURE, id); }

void btrcShimPictureSetSourceRect(BtrcShimControl *picture, bool active, double x, double y, double width, double height) {
    if (!picture || picture->type != PICTURE) { return; }
    if (!active) {
        if (!picture->cropActive) { return; }
        picture->cropActive = false;
        picture->cropX = 0.0;
        picture->cropY = 0.0;
        picture->cropW = 1.0;
        picture->cropH = 1.0;
        btrcWaylandControlDamaged(picture);
        return;
    }
    if (picture->cropActive && picture->cropX == x && picture->cropY == y && picture->cropW == width && picture->cropH == height) { return; }
    picture->cropActive = true;
    picture->cropX = x;
    picture->cropY = y;
    picture->cropW = width;
    picture->cropH = height;
    btrcWaylandControlDamaged(picture);
}

void btrcShimPictureSet(BtrcShimControl *picture, const unsigned char *pixels, int width, int height) {
    unsigned char *copy = NULL;
    size_t size;
    if (pixels && pixelSize(width, height, &size)) {
        copy = malloc(size);
        if (!copy) { return; }
        memcpy(copy, pixels, size);
    }
    btrcWaylandPictureStorage(picture, copy, copy ? (size_t)width * 4 : 0,
                            copy ? width : 0, copy ? height : 0, BTRC_WL_RGBA, NULL, NULL, NULL);
}

static double fitPicture(BtrcWaylandRect *frame, const BtrcShimControl *picture) {
    double sw = picture->cropActive ? picture->width * picture->cropW : (double)picture->width;
    double sh = picture->cropActive ? picture->height * picture->cropH : (double)picture->height;
    if (!(sw > 0.0) || !(sh > 0.0)) { return 0.0; }
    double fit = smaller(frame->width / sw, frame->height / sh);
    frame->x += (frame->width - sw * fit) / 2;
    frame->y += (frame->height - sh * fit) / 2;
    frame->width = sw * fit;
    frame->height = sh * fit;
    return fit;
}

/* Map damage through the same aspect fit as draw(). A bilinear sample
 * can see a changed texel up to half a source pixel outside its edges. */
static void damagePicture(const BtrcShimControl *picture, const BtrcWaylandDamage *damage) {
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
        for (size_t i = 0; i < w->visible.count; i++) {
            if (w->visible.items[i].control != picture) { continue; }
            BtrcWaylandPlacement p = w->visible.items[i];
            double fit = fitPicture(&p.frame, picture);
            if (!(fit > 0)) { continue; }
            if (picture->cropActive || !damage || !damage->count) { damagePlacement(w, &p); continue; }
            BtrcWaylandRect frame = p.frame;
            for (int j = 0; j < damage->count; j++) {
                BtrcWaylandPixelRect r = damage->rects[j];
                double x = larger(0, r.left - 0.5), y = larger(0, r.top - 0.5);
                p.frame = (BtrcWaylandRect){frame.x + x * fit, frame.y + y * fit,
                    (smaller(picture->width, r.right + 0.5) - x) * fit,
                    (smaller(picture->height, r.bottom + 0.5) - y) * fit};
                damagePlacement(w, &p);
            }
        }
    }
}

void btrcWaylandPictureStorage(BtrcShimControl *picture, unsigned char *pixels, size_t stride,
                               int width, int height, enum BtrcWaylandPixelLayout layout,
                               void *owner, void (*release)(void *), const BtrcWaylandDamage *damage) {
    /* Clearing a picture that shows nothing changes nothing: a shared frame
     * on the direct path clears it for every frame. */
    if (!pixels && !picture->image && !release && !picture->releaseImage) { return; }
    bool resized = !picture->image || !pixels || picture->width != width || picture->height != height;
    if (resized && picture->image) { damagePicture(picture, NULL); }
    if (resized || picture->layout != layout) { damage = NULL; }
    if (picture->releaseImage) { picture->releaseImage(picture->imageOwner); }
    else { free(picture->image); }
    picture->image = pixels;
    picture->stride = stride;
    picture->width = width;
    picture->height = height;
    picture->layout = layout;
    picture->imageOwner = owner;
    picture->releaseImage = release;
    if (resized) { btrcWaylandAccessibilityChanged(); }
    if (pixels) { damagePicture(picture, damage); }
}

void btrcWaylandPictureCaptureSource(BtrcShimControl *picture, BtrcWaylandPictureCapture capture, void *owner) {
    picture->capture = capture;
    picture->captureOwner = owner;
}

void btrcShimWindowBeginPlacement(BtrcShimWindow *window) {
    clearPlacements(&window->pending);
    window->placementFailed = false;
}

void btrcShimWindowPlace(BtrcShimWindow *window, BtrcShimControl *control, double x, double y, double width, double height,
                         double clipX, double clipY, double clipWidth, double clipHeight) {
    BtrcWaylandPlacements *list = &window->pending;
    if (window->placementFailed || (control && control->closed)) { return; }
    if (list->count == list->capacity) {
        size_t n = list->capacity ? list->capacity * 2 : 16;
        size_t slot = sizeof(*list->items) + sizeof(*list->matches);
        if (n < list->capacity || n > SIZE_MAX / slot) { window->placementFailed = true; return; }
        BtrcWaylandPlacement *items = realloc(list->items, n * slot);
        if (!items) { window->placementFailed = true; return; }
        list->capacity = n;
        list->items = items;
        list->matches = (unsigned char *)items + n * sizeof(*items);
    }
    if (control) { control->refs++; }
    list->items[list->count++] = (BtrcWaylandPlacement){control, {x,y,width,height}, {clipX,clipY,clipWidth,clipHeight}};
}

void btrcShimWindowPlaceHole(BtrcShimWindow *window, double x, double y, double width, double height,
                             double clipX, double clipY, double clipWidth, double clipHeight) {
    btrcShimWindowPlace(window, NULL, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

static bool samePlacement(const BtrcWaylandPlacement *a, const BtrcWaylandPlacement *b) {
    return a->control == b->control &&
           a->frame.x == b->frame.x && a->frame.y == b->frame.y && a->frame.width == b->frame.width && a->frame.height == b->frame.height &&
           a->clip.x == b->clip.x && a->clip.y == b->clip.y && a->clip.width == b->clip.width && a->clip.height == b->clip.height;
}

static bool fillsArea(const BtrcWaylandPlacement *p, int left, int top, int right, int bottom, double scale, bool opaque);

/* What the controls are composed over: nothing, one colour, or a picture.
 * A background of another size than the frame is not shown. */
enum SceneBackground { BACKGROUND_NONE, BACKGROUND_COLOR, BACKGROUND_PICTURE };

static enum SceneBackground backgroundKind(const BtrcShimWindow *w, int width, int height) {
    if (!w->background || w->backgroundWidth != width || w->backgroundHeight != height) { return BACKGROUND_NONE; }
    return w->backgroundUniform ? BACKGROUND_COLOR : BACKGROUND_PICTURE;
}

/* Whether the frame was composed over the background shown now, and that
 * background is the same everywhere, so moved pixels keep their colour. */
static bool sameEvenBackground(const BtrcShimWindow *w, int width, int height) {
    enum SceneBackground kind = backgroundKind(w, width, height);
    return kind != BACKGROUND_PICTURE && (int)kind == w->paintedBackground &&
           (kind == BACKGROUND_NONE || memcmp(w->backgroundColor, w->paintedColor, 4) == 0);
}

static BtrcWaylandPixelRect meet(BtrcWaylandPixelRect a, BtrcWaylandPixelRect b) {
    BtrcWaylandPixelRect r = {a.left > b.left ? a.left : b.left, a.top > b.top ? a.top : b.top,
                              a.right < b.right ? a.right : b.right, a.bottom < b.bottom ? a.bottom : b.bottom};
    if (r.left >= r.right || r.top >= r.bottom) { r.right = r.left; r.bottom = r.top; }
    return r;
}

static BtrcWaylandPixelRect moveRect(BtrcWaylandPixelRect r, int dx, int dy) {
    return (BtrcWaylandPixelRect){r.left + dx, r.top + dy, r.right + dx, r.bottom + dy};
}

static void damageRect(BtrcShimWindow *w, BtrcWaylandPixelRect r) { damagePixels(w, r.left, r.top, r.right, r.bottom); }

/* Coordinates that are binary fractions of bounded size add, subtract and
 * scale by a power of two exactly, so drawing a moved placement paints the
 * moved pixels bit for bit. */
static bool binaryFraction(double v) { return v > -1048576.0 && v < 1048576.0 && v * 256.0 == floor(v * 256.0); }

static bool exactRect(BtrcWaylandRect r) {
    return binaryFraction(r.x) && binaryFraction(r.y) && binaryFraction(r.width) && binaryFraction(r.height);
}

static bool sameRect(BtrcWaylandRect a, BtrcWaylandRect b) {
    return a.x == b.x && a.y == b.y && a.width == b.width && a.height == b.height;
}

/* Whether a control paints the same wherever it is placed. Animated,
 * external and owner-drawn controls are repainted instead. */
static bool movable(const BtrcShimControl *c) {
    return c && !c->closed && !c->running && c->type != EXTERNAL && c->type != DRAWN && (c->type != PICTURE || c->image);
}

enum { SCROLL_LOOKAHEAD = 64, SCROLL_MATCHES = 4, SCROLL_AREA = 64 * 64 };

/* Scrolling moves a run of placements by one offset inside one viewport: a
 * moved placement keeps the viewport's clip, or its clip moves with it. Where
 * only those moved placements cover a pixel, in the same order, over
 * placements that paint one colour there, the pixel a full repaint draws now
 * is the one the frame holds at the offset back. So the frame is moved, and
 * only the rest is damaged: the area scrolled into view, the placements that
 * did not move with the run, as they are and where their old pixels went,
 * other placements over the area, and the damage still waiting to be drawn,
 * moved with the pixels it covers. Drawing commutes with a move bit for bit
 * only at a power-of-two scale and binary-fraction coordinates; other moves
 * are damaged as they were and as they are. */
static bool scrollPlacements(BtrcShimWindow *w, const BtrcWaylandPlacements *before, const BtrcWaylandPlacements *after,
                             size_t head, size_t tail) {
    double scale = btrcWaylandWindowPixelDensity(w->native);
    int width = btrcWaylandWindowPixelWidth(w->native), height = btrcWaylandWindowPixelHeight(w->native);
    if (!(scale == 1.0 || scale == 2.0 || scale == 4.0) || w->damageAll || !sameEvenBackground(w, width, height) || !w->frame ||
        w->frame != w->native->pixels || w->frameSerial != w->native->pixelsSerial ||
        w->frameWidth != width || w->frameHeight != height || w->frameScale != scale) { return false; }
    size_t n = before->count - tail, m = after->count - tail;
    if (n <= head || m <= head) { return false; }
    unsigned char *movedBefore = before->matches, *movedAfter = after->matches;
    memset(movedBefore, 0, n - head);
    memset(movedAfter, 0, m - head);
    bool known = false, viewKnown = false;
    double dx = 0, dy = 0;
    BtrcWaylandRect clip = {0, 0, 0, 0};
    size_t matches = 0, next = head;
    for (size_t i = head; i < m; i++) {
        const BtrcWaylandPlacement *a = &after->items[i];
        if (!movable(a->control) || !exactRect(a->frame) || !exactRect(a->clip)) { continue; }
        size_t limit = n - next > SCROLL_LOOKAHEAD ? next + SCROLL_LOOKAHEAD : n;
        for (size_t k = next; k < limit; k++) {
            const BtrcWaylandPlacement *b = &before->items[k];
            if (b->control != a->control) { continue; }
            if (!known) {
                dx = a->frame.x - b->frame.x;
                dy = a->frame.y - b->frame.y;
                known = (dx != 0 || dy != 0) && binaryFraction(dx) && binaryFraction(dy) &&
                        dx * scale == floor(dx * scale) && dy * scale == floor(dy * scale);
                if (!known) { return false; }
            }
            /* The clip either stays, as the scrolled viewport does, or moves
             * with the placement, as a scrolled card's clip of its contents. */
            if (!viewKnown && sameRect(a->clip, b->clip)) { clip = a->clip; viewKnown = true; }
            bool stays = sameRect(a->clip, clip) && sameRect(b->clip, clip);
            bool carried = exactRect(b->clip) && a->clip.x == b->clip.x + dx && a->clip.y == b->clip.y + dy &&
                           a->clip.width == b->clip.width && a->clip.height == b->clip.height;
            if ((stays || carried) && exactRect(b->frame) &&
                a->frame.x == b->frame.x + dx && a->frame.y == b->frame.y + dy &&
                a->frame.width == b->frame.width && a->frame.height == b->frame.height) {
                movedAfter[i - head] = movedBefore[k - head] = 1;
                matches++;
                next = k + 1;
            }
            break;
        }
    }
    int sx = (int)(dx * scale), sy = (int)(dy * scale);
    BtrcWaylandPixelRect view = {bound(clip.x, scale, width), bound(clip.y, scale, height),
                                 bound(clip.x + clip.width, scale, width), bound(clip.y + clip.height, scale, height)};
    BtrcWaylandPixelRect kept = meet(view, moveRect(view, sx, sy));
    if (!known || !viewKnown || matches < SCROLL_MATCHES || (long long)(kept.right - kept.left) * (kept.bottom - kept.top) < SCROLL_AREA) {
        return false;
    }
    BtrcWaylandPixelRect source = moveRect(kept, -sx, -sy);
    BtrcWaylandPixelRect span = {kept.left < source.left ? kept.left : source.left, kept.top < source.top ? kept.top : source.top,
                                 kept.right > source.right ? kept.right : source.right, kept.bottom > source.bottom ? kept.bottom : source.bottom};
    BtrcWaylandDamage waiting = w->damage;
    /* Move the frame: rows in the order that reads each before it is written. */
    int rowBytes = (kept.right - kept.left) * 4;
    if (sy > 0) {
        for (int y = kept.bottom - 1; y >= kept.top; y--) {
            memmove(w->frame + (size_t)y * width + kept.left, w->frame + (size_t)(y - sy) * width + kept.left - sx, (size_t)rowBytes);
        }
    } else {
        for (int y = kept.top; y < kept.bottom; y++) {
            memmove(w->frame + (size_t)y * width + kept.left, w->frame + (size_t)(y - sy) * width + kept.left - sx, (size_t)rowBytes);
        }
    }
    btrcWaylandDamageAdd(&w->moved, kept.left, kept.top, kept.right, kept.bottom);
    w->sceneDirty = true;
    /* What scrolled into view. */
    damageRect(w, (BtrcWaylandPixelRect){view.left, view.top, view.right, kept.top});
    damageRect(w, (BtrcWaylandPixelRect){view.left, kept.bottom, view.right, view.bottom});
    damageRect(w, (BtrcWaylandPixelRect){view.left, kept.top, kept.left, kept.bottom});
    damageRect(w, (BtrcWaylandPixelRect){kept.right, kept.top, view.right, kept.bottom});
    for (int i = 0; i < waiting.count; i++) { damageRect(w, meet(moveRect(waiting.rects[i], sx, sy), kept)); }
    BtrcWaylandPixelRect r;
    for (size_t i = 0; i < after->count; i++) {
        if (i >= head && i < m) { continue; }
        const BtrcWaylandPlacement *p = &after->items[i];
        if (!placementPixels(p, scale, width, height, &r) || meet(r, span).left == meet(r, span).right) { continue; }
        if (fillsArea(p, span.left, span.top, span.right, span.bottom, scale, false)) { continue; }
        damageRect(w, meet(r, kept));
        damageRect(w, meet(moveRect(r, sx, sy), kept));
    }
    for (size_t i = head; i < n; i++) {
        if (movedBefore[i - head]) { continue; }
        damagePlacement(w, &before->items[i]);
        if (placementPixels(&before->items[i], scale, width, height, &r)) { damageRect(w, meet(moveRect(r, sx, sy), kept)); }
    }
    for (size_t i = head; i < m; i++) {
        if (!movedAfter[i - head]) { damagePlacement(w, &after->items[i]); }
    }
    return true;
}

/* The pixels a placement paints: the centres in its frame and clip. */
static BtrcWaylandPixelRect paintedPixels(const BtrcWaylandPlacement *p, double scale, int width, int height) {
    BtrcWaylandPixelRect r = {bound(larger(p->frame.x, p->clip.x), scale, width), bound(larger(p->frame.y, p->clip.y), scale, height),
                              bound(smaller(p->frame.x + p->frame.width, p->clip.x + p->clip.width), scale, width),
                              bound(smaller(p->frame.y + p->frame.height, p->clip.y + p->clip.height), scale, height)};
    if (!(p->frame.width > 0 && p->frame.height > 0) || r.left >= r.right || r.top >= r.bottom) { r.right = r.left; r.bottom = r.top; }
    return r;
}

/* The same control at the same frame paints the same pixel wherever both
 * clips hold it: damage what `from` painted that `to` does not, a pixel
 * wider on each side as damagePlacement is. */
static void damageClipChange(BtrcShimWindow *w, const BtrcWaylandPlacement *from, const BtrcWaylandPlacement *to,
                             double scale, int width, int height) {
    if (from->control->type == PICTURE && !from->control->image) { return; }
    BtrcWaylandPixelRect a = paintedPixels(from, scale, width, height), b = meet(paintedPixels(to, scale, width, height), a);
    if (a.left == a.right) { return; }
    if (b.left == b.right) { damageRect(w, (BtrcWaylandPixelRect){a.left - 1, a.top - 1, a.right + 1, a.bottom + 1}); return; }
    if (a.top < b.top) { damageRect(w, (BtrcWaylandPixelRect){a.left - 1, a.top - 1, a.right + 1, b.top + 1}); }
    if (b.bottom < a.bottom) { damageRect(w, (BtrcWaylandPixelRect){a.left - 1, b.bottom - 1, a.right + 1, a.bottom + 1}); }
    if (a.left < b.left) { damageRect(w, (BtrcWaylandPixelRect){a.left - 1, b.top - 1, b.left + 1, b.bottom + 1}); }
    if (b.right < a.right) { damageRect(w, (BtrcWaylandPixelRect){b.right - 1, b.top - 1, a.right + 1, b.bottom + 1}); }
}

/* A fill that moved or changed size paints its one colour, as before, over
 * the inside both frames share away from their edges, corners and border:
 * damage the rest of what it painted, before and after. */
static bool damageFillChange(BtrcShimWindow *w, const BtrcWaylandPlacement *from, const BtrcWaylandPlacement *to,
                             double scale, int width, int height) {
    const BtrcShimControl *c = to->control;
    if (!c || c->type != FILL) { return false; }
    BtrcWaylandPixelRect a = paintedPixels(from, scale, width, height), b = paintedPixels(to, scale, width, height);
    if (a.left == a.right || b.left == b.right) { return false; }
    int edge = (int)ceil((c->radius + c->borderWidth) * scale) + 2;
    BtrcWaylandPixelRect inside = meet(a, b);
    inside = (BtrcWaylandPixelRect){inside.left + edge, inside.top + edge, inside.right - edge, inside.bottom - edge};
    if (inside.left >= inside.right || inside.top >= inside.bottom ||
        !fillsArea(from, inside.left, inside.top, inside.right, inside.bottom, scale, false) ||
        !fillsArea(to, inside.left, inside.top, inside.right, inside.bottom, scale, false)) { return false; }
    BtrcWaylandPixelRect all = {(a.left < b.left ? a.left : b.left) - 1, (a.top < b.top ? a.top : b.top) - 1,
                                (a.right > b.right ? a.right : b.right) + 1, (a.bottom > b.bottom ? a.bottom : b.bottom) + 1};
    damageRect(w, (BtrcWaylandPixelRect){all.left, all.top, all.right, inside.top});
    damageRect(w, (BtrcWaylandPixelRect){all.left, inside.bottom, all.right, all.bottom});
    damageRect(w, (BtrcWaylandPixelRect){all.left, inside.top, inside.left, inside.bottom});
    damageRect(w, (BtrcWaylandPixelRect){inside.right, inside.top, all.right, inside.bottom});
    return true;
}

/* A pixel outside every placement that differs between the two passes is
 * covered by the same placements in the same order, so it paints the same.
 * The passes share their unchanged start and end; what lies between them is
 * damaged, as it was and as it is, unless it scrolled, is the same control
 * at the same frame in the same order with only its clip changed, or is a
 * fill in the same order that moved or changed size.
 * A control's own changes damage it when they happen
 * (btrcWaylandControlChanged). */
static void damagePlacementChanges(BtrcShimWindow *w, const BtrcWaylandPlacements *before, const BtrcWaylandPlacements *after) {
    size_t n = before->count, m = after->count, head = 0, tail = 0;
    while (head < n && head < m && samePlacement(&before->items[head], &after->items[head])) { head++; }
    while (tail < n - head && tail < m - head && samePlacement(&before->items[n - 1 - tail], &after->items[m - 1 - tail])) { tail++; }
    if (scrollPlacements(w, before, after, head, tail)) { return; }
    /* A rejected scroll may have marked some of the old placements. */
    unsigned char *paired = before->matches;
    if (n - tail > head) { memset(paired, 0, n - tail - head); }
    double scale = btrcWaylandWindowPixelDensity(w->native);
    int width = btrcWaylandWindowPixelWidth(w->native), height = btrcWaylandWindowPixelHeight(w->native);
    size_t next = head;
    for (size_t i = head; i < m - tail; i++) {
        const BtrcWaylandPlacement *a = &after->items[i];
        bool kept = false;
        size_t limit = n - tail - next > SCROLL_LOOKAHEAD ? next + SCROLL_LOOKAHEAD : n - tail;
        for (size_t k = next; a->control && !a->control->closed && k < limit; k++) {
            const BtrcWaylandPlacement *b = &before->items[k];
            if (b->control != a->control) { continue; }
            if (sameRect(a->frame, b->frame)) {
                paired[k - head] = 1;
                next = k + 1;
                kept = true;
                damageClipChange(w, b, a, scale, width, height);
                damageClipChange(w, a, b, scale, width, height);
            } else if (damageFillChange(w, b, a, scale, width, height)) {
                paired[k - head] = 1;
                next = k + 1;
                kept = true;
            }
            break;
        }
        if (!kept) { damagePlacement(w, a); }
    }
    for (size_t i = head; i < n - tail; i++) {
        if (!paired[i - head]) { damagePlacement(w, &before->items[i]); }
    }
}

static bool placed(const BtrcShimWindow *w, const BtrcShimControl *control) {
    for (size_t i = 0; i < w->visible.count; ++i) {
        const BtrcWaylandPlacement *p = &w->visible.items[i];
        if (p->control == control && p->frame.width > 0 && p->frame.height > 0 &&
            p->clip.width > 0 && p->clip.height > 0) { return true; }
    }
    return false;
}

void btrcShimWindowEndPlacement(BtrcShimWindow *window) {
    if (window->placementFailed) { clearPlacements(&window->pending); return; }
    BtrcWaylandPlacements previous = window->visible;
    window->visible = window->pending;
    btrcWaylandAccessibilityChanged();
    window->pending = previous;
    damagePlacementChanges(window, &window->pending, &window->visible);
    if (window->tooltipTarget) {
        const BtrcWaylandPlacement *p = inputTarget(window, window->tooltipX, window->tooltipY);
        if (!p || p->control != window->tooltipTarget) { dismissTooltip(window); }
    }
    if (window->menu && window->focused && !placed(window, window->focused)) {
        btrcWaylandSelectClose(window->menu, true, false);
    }
    if (window->rangeDrag && !placed(window, window->rangeDrag)) { window->rangeDrag = NULL; }
    if (window->pressed && !placed(window, window->pressed)) { window->pressed = NULL; window->pressKey = 0; }
    if (window->hovered && !placed(window, window->hovered)) { window->hovered = NULL; }
    if (window->focused && !placed(window, window->focused)) {
        if (window->focused->type == EXTERNAL && window->focused->externalMethods && window->focused->externalMethods->focus) {
            window->focused->externalMethods->focus(window->focused->externalState, false);
        }
        btrcWaylandQueueEvent(window->native->display, (BtrcShimEvent){.type = BTRC_SHIM_EVENT_CONTROL_FOCUS_LOST,
            .window = btrcShimWindowId(window), .control = window->focused->id});
        window->focused = NULL;
    }
    for (size_t i = 0; i < window->pending.count; i++) {
        BtrcShimControl *c = window->pending.items[i].control;
        if (c && c->type == EXTERNAL && c->externalWindow == window && !placed(window, c)) {
            hideExternal(c);
        }
    }
    double scale = btrcWaylandWindowScale(window->native);
    for (size_t i = 0; i < window->visible.count; i++) {
        const BtrcWaylandPlacement *p = &window->visible.items[i];
        BtrcShimControl *c = p->control;
        if (!c || c->closed || c->type != EXTERNAL) { continue; }
        int px = (int)floor(p->frame.x + 0.5);
        int py = (int)floor(p->frame.y + 0.5);
        int pw = (int)floor(p->frame.width + 0.5);
        int ph = (int)floor(p->frame.height + 0.5);
        bool vis = pw > 0 && ph > 0 && p->clip.width > 0 && p->clip.height > 0;
        c->externalWindow = window;
        if (vis != c->externalVisible || px != c->externalX || py != c->externalY ||
            pw != c->externalWidth || ph != c->externalHeight || scale != c->externalScale) {
            c->externalVisible = vis;
            c->externalX = px;
            c->externalY = py;
            c->externalWidth = pw;
            c->externalHeight = ph;
            c->externalScale = scale;
            if (c->externalMethods && c->externalMethods->place) {
                c->externalMethods->place(c->externalState, px, py, pw, ph, vis, scale);
            }
        }
    }
    clearPlacements(&window->pending);
    size_t blurs = 0;
    int *region = materialRegion(window, &blurs);
    if (region || !blurs) { btrcWaylandWindowSetBlur(window->native, region, blurs); }
    free(region);
    if (window->native->batchDepth > 0) {
        window->native->batchScenePending = true;
    } else {
        btrcWaylandScenePresent(window);
    }
}

static inline void over(unsigned char *dst, const unsigned char *src) {
    unsigned sa = src[3], da = dst[3];
    if (!sa) { return; }
    if (sa == 255 || !da) { memcpy(dst, src, 4); return; }
    if (da == 255) {
        /* The general formula with its divisor known: 255 * 255. */
        for (int i = 0; i < 3; i++) { dst[i] = (unsigned char)((src[i] * sa * 255 + dst[i] * 255 * (255 - sa) + 32512) / 65025); }
        return;
    }
    unsigned alpha = sa * 255 + da * (255 - sa);
    for (int i = 0; i < 3; i++) {
        dst[i] = (unsigned char)((src[i] * sa * 255 + dst[i] * da * (255 - sa) + alpha / 2) / alpha);
    }
    dst[3] = (unsigned char)((alpha + 127) / 255);
}

/* Store straight RGBA, including the alpha of a translucent background. */
static void storeColor(unsigned char *dst, size_t bytes, const unsigned char color[4]) {
    memcpy(dst, color, 4);
    for (size_t done = 4; done < bytes;) {
        size_t step = done < bytes - done ? done : bytes - done;
        memcpy(dst + done, dst, step);
        done += step;
    }
}

/* over() along a run of one colour. An opaque colour is stored; over an
 * opaque destination the blend's divisor is known and the colour's part is
 * the same for every pixel. */
static void blendSpan(unsigned char *dst, int count, const unsigned char color[4]) {
    unsigned sa = color[3];
    if (!sa || count <= 0) { return; }
    if (sa == 255) {
        storeColor(dst, (size_t)count * 4, color);
        return;
    }
#if SCENE_LITTLE_ENDIAN
    const uint32_t alphaMask = 0xff000000u;
#else
    const uint32_t alphaMask = 0x000000ffu;
#endif
    uint32_t opaque = alphaMask;
    for (int i = 0; i < count; i++) { uint32_t v; memcpy(&v, dst + (size_t)i * 4, 4); opaque &= v; }
    if ((opaque & alphaMask) != alphaMask) {
        for (int i = 0; i < count; i++) { over(dst + (size_t)i * 4, color); }
        return;
    }
    /* With t = s*sa + d*(255-sa) + 128, (t + (t >> 8)) >> 8 is over()'s
     * (s*sa*255 + d*255*(255-sa) + 32512) / 65025 for every s, d and sa,
     * and t stays under 65536: two channels of a word, 16 bits apart, are
     * worked out at once. The alpha channel's part keeps it at 255. */
    uint32_t weight = 255 - sa;
    uint32_t base[4] = {color[0] * sa + 128, color[1] * sa + 128, color[2] * sa + 128, 255 * 255 + 128 - 255 * weight};
#if SCENE_LITTLE_ENDIAN
    uint32_t low = base[0] | base[2] << 16, high = base[1] | base[3] << 16;
#else
    uint32_t low = base[3] | base[1] << 16, high = base[2] | base[0] << 16;
#endif
    for (int i = 0; i < count; i++) {
        uint32_t v;
        memcpy(&v, dst + (size_t)i * 4, 4);
        uint32_t even = low + (v & 0x00ff00ffu) * weight, odd = high + (v >> 8 & 0x00ff00ffu) * weight;
        even = (even + (even >> 8 & 0x00ff00ffu)) >> 8 & 0x00ff00ffu;
        odd = (odd + (odd >> 8 & 0x00ff00ffu)) >> 8 & 0x00ff00ffu;
        v = even | odd << 8;
        memcpy(dst + (size_t)i * 4, &v, 4);
    }
}

static int bound(double position, double scale, int maximum) {
    double pixel = ceil(position * scale - 0.5);
    if (!(pixel > 0)) { return 0; }
    return pixel < maximum ? (int)pixel : maximum;
}

static inline bool rounded(BtrcWaylandRect frame, double radius, double x, double y) {
    double dx = larger(larger(frame.x + radius - x, x - (frame.x + frame.width - radius)), 0);
    double dy = larger(larger(frame.y + radius - y, y - (frame.y + frame.height - radius)), 0);
    return dx * dx + dy * dy <= radius * radius;
}

/* rounded(), answered at once for a point inside the frame's straight band
 * across or down, where no corner can reach it. */
static inline bool insideRounded(BtrcWaylandRect frame, double radius, double x, double y) {
    double edge = 1.0 / 64, band = radius + edge;
    if (x >= frame.x + edge && x <= frame.x + frame.width - edge && y >= frame.y + edge && y <= frame.y + frame.height - edge &&
        ((x >= frame.x + band && x <= frame.x + frame.width - band) || (y >= frame.y + band && y <= frame.y + frame.height - band))) {
        return true;
    }
    return rounded(frame, radius, x, y);
}

static inline unsigned coverage(BtrcWaylandRect frame, double radius, double x, double y, double scale) {
    if (radius <= 0) { return 16; }
    /* The outermost samples bound all sixteen. A pixel whose samples lie
     * inside the frame and inside its straight band across or down is
     * covered, so only pixels at an edge or a corner take the full test. */
    double left = x + (0.5 / 4 - 0.5) / scale, right = x + (3.5 / 4 - 0.5) / scale;
    double top = y + (0.5 / 4 - 0.5) / scale, bottom = y + (3.5 / 4 - 0.5) / scale;
    double edge = 1.0 / 64, band = radius + edge;
    if (left >= frame.x + edge && right <= frame.x + frame.width - edge &&
        top >= frame.y + edge && bottom <= frame.y + frame.height - edge &&
        ((left >= frame.x + band && right <= frame.x + frame.width - band) ||
         (top >= frame.y + band && bottom <= frame.y + frame.height - band))) {
        return 16;
    }
    /* rounded() measures each sample's distance past the frame's inner
     * rectangle. Rounding is monotonic, so a sample's distance lies between
     * the least and the greatest the samples' box has, worked out the same
     * way: a box wholly inside or wholly outside counts all or none. */
    double a = frame.x + radius, b = frame.x + frame.width - radius;
    double c = frame.y + radius, d = frame.y + frame.height - radius;
    double far = larger(larger(larger(a - left, left - b), 0), larger(larger(a - right, right - b), 0));
    double down = larger(larger(larger(c - top, top - d), 0), larger(larger(c - bottom, bottom - d), 0));
    if (far * far + down * down <= radius * radius) { return 16; }
    double near = right < a ? a - right : left > b ? left - b : 0;
    double up = bottom < c ? c - bottom : top > d ? top - d : 0;
    if (!(near * near + up * up <= radius * radius)) { return 0; }
    unsigned count = 0;
    for (unsigned v = 0; v < 4; v++) {
        for (unsigned u = 0; u < 4; u++) {
            count += rounded(frame, radius, x + ((u + 0.5) / 4 - 0.5) / scale, y + ((v + 0.5) / 4 - 0.5) / scale);
        }
    }
    return count;
}

/* At one source pixel per display pixel, aligned samples have a single
 * nonzero weight. Read that pixel directly, including on padded DMA-BUFs
 * whose first row need not be word aligned. */
static bool drawAlignedPicture(const BtrcShimControl *c, BtrcWaylandRect frame, double fit, double scale,
                               unsigned char *pixels, int width, int left, int top, int right, int bottom) {
    if (left >= right || top >= bottom) { return true; }
    if (c->cropActive || !(scale == 1 || scale == 2 || scale == 4) || fit * scale != 1) { return false; }
    double originX = frame.x * scale, originY = frame.y * scale;
    if (floor(originX) != originX || floor(originY) != originY ||
        left < originX || top < originY || right > originX + c->width || bottom > originY + c->height) { return false; }
    int sx = (int)(left - originX), sy = (int)(top - originY);
    for (int y = top; y < bottom; ++y, ++sy) {
        const unsigned char *src = c->image + (size_t)sy * c->stride + (size_t)sx * 4;
        unsigned char *dst = pixels + ((size_t)y * width + left) * 4;
        for (int x = left; x < right; ++x, src += 4, dst += 4) {
            if (c->layout == BTRC_WL_RGBA) { over(dst, src); continue; }
            if (c->layout == BTRC_WL_DRM_XRGB || src[3] == 255) {
                dst[0] = src[2]; dst[1] = src[1]; dst[2] = src[0]; dst[3] = 255;
            } else if (src[3]) {
                unsigned a = src[3];
                unsigned char color[4] = {0, 0, 0, src[3]};
                for (int k = 0; k < 3; ++k) {
                    unsigned v = src[2 - k];
                    color[k] = v >= a ? 255 : (unsigned char)((v * 255 + a / 2) / a);
                }
                over(dst, color);
            }
        }
    }
    return true;
}

static void sample(const BtrcShimControl *c, double x, double y, unsigned char pixel[4]) {
    x = larger(0, smaller(x, c->width - 1));
    y = larger(0, smaller(y, c->height - 1));
    int left = (int)x, top = (int)y;
    double alpha = 0, rgb[3] = {0};
    for (int j = 0; j < 2; j++) {
        int sy = top + j < c->height ? top + j : top;
        double wy = j ? y - top : 1.0 - (y - top);
        for (int i = 0; i < 2; i++) {
            int sx = left + i < c->width ? left + i : left;
            const unsigned char *p = c->image + (size_t)sy * c->stride + (size_t)sx * 4;
            double weight = wy * (i ? x - left : 1.0 - (x - left));
            unsigned a = c->layout == BTRC_WL_DRM_XRGB ? 255 : p[3];
            alpha += weight * a;
            for (int k = 0; k < 3; k++) {
                /* DRM channels are premultiplied BGR. The regular picture
                 * stores straight RGB. Accumulate both before dividing. */
                double channel = c->layout == BTRC_WL_RGBA ? (double)a * p[k] : 255.0 * (p[2-k] < a ? p[2-k] : a);
                rgb[k] += weight * channel;
            }
        }
    }
    for (int k = 0; k < 3; k++) { pixel[k] = alpha ? (unsigned char)(rgb[k] / alpha + 0.5) : 0; }
    pixel[3] = (unsigned char)(alpha + 0.5);
}

static void levelPixel(const BtrcShimControl *c, BtrcWaylandRect frame, double px, double py, bool dark, unsigned char color[4]) {
    static const unsigned char normal[] = {80,190,110,255}, warning[] = {235,180,50,255}, critical[] = {220,70,70,255};
    unsigned char rest = dark ? 72 : 200;
    bool inside = py >= frame.y + 1 && py < frame.y + frame.height - 1 &&
                  px >= frame.x + 1 && px < frame.x + 1 + (frame.width - 2) * c->value;
    if (inside) { memcpy(color, c->value >= c->critical ? critical : c->value >= c->warning ? warning : normal, 4); }
    else { color[0] = color[1] = color[2] = rest; color[3] = 255; }
}

/* Geometry is shared by rendering and pointer routing, all in logical points. */
typedef struct { double start, length, travel, maximum; } ScrollThumb;

static ScrollThumb scrollThumb(const BtrcShimControl *bar, BtrcWaylandRect frame) {
    double size = bar->vertical ? frame.height : frame.width;
    double track = larger(0, size - 4);
    double maximum = larger(0, bar->content - bar->viewport);
    double length = maximum ? smaller(track, larger(40, track * bar->viewport / bar->content)) : track;
    double travel = track - length;
    return (ScrollThumb){2 + (maximum ? travel * bar->value / maximum : 0), length, travel, maximum};
}

static bool contains(BtrcWaylandRect area, double x, double y) {
    return x >= area.x && x < area.x + area.width && y >= area.y && y < area.y + area.height;
}

static const BtrcWaylandPlacement *inputTarget(BtrcShimWindow *w, double x, double y) {
    for (size_t i = w->visible.count; i > 0; --i) {
        const BtrcWaylandPlacement *p = &w->visible.items[i-1];
        if (w->pressed && (w->pressed->field || w->pressed->type == EXTERNAL)) {
            if (p->control == w->pressed) { return p; }
        } else if (w->rangeDrag) {
            if (p->control == w->rangeDrag) { return p; }
        } else if (contains(p->frame, x, y) && contains(p->clip, x, y)) {
            if (!p->control) { return NULL; }
            if (!p->control->closed && (p->control->type == SCROLLBAR || p->control->type == BUTTON || p->control->type == SLIDER || p->control->type == EXTERNAL || p->control->field || p->control->select)) {
                return p->control->enabled && (!p->control->select || btrcWaylandSelectAvailable(p->control->select)) ? p : NULL;
            }
        }
    }
    return NULL;
}

static bool controlEvent(BtrcShimWindow *w, BtrcShimControl *c, unsigned type) {
    int data1 = 0;
    if (type == BTRC_SHIM_EVENT_CONTROL_ACTIVATED && c->type == BUTTON && c->button && c->buttonMethods && c->buttonMethods->onActivate) {
        data1 = c->buttonMethods->onActivate(c->button);
        w->sceneDirty = true;
    }
    return btrcWaylandQueueEvent(w->native->display, (BtrcShimEvent){.type=type, .window=btrcShimWindowId(w), .control=c->id, .data1=data1});
}

static bool setFocus(BtrcShimWindow *w, BtrcShimControl *c) {
    BtrcShimControl *previous = w->focused;
    if (previous == c) { return true; }
    w->focused = c;
    btrcWaylandAccessibilityChanged();
    w->pressed = NULL;
    w->pressKey = 0;
    w->sceneDirty = true;
    if (previous && previous->type == EXTERNAL && previous->externalMethods && previous->externalMethods->focus) {
        previous->externalMethods->focus(previous->externalState, false);
    }
    if (c && c->type == EXTERNAL && c->externalMethods && c->externalMethods->focus) {
        c->externalMethods->focus(c->externalState, true);
    }
    return (!previous || controlEvent(w, previous, BTRC_SHIM_EVENT_CONTROL_FOCUS_LOST)) &&
           (!c || controlEvent(w, c, BTRC_SHIM_EVENT_CONTROL_FOCUS_GAINED));
}

static BtrcShimControl *tabControl(const BtrcShimWindow *w, bool backwards) {
    size_t count = w->visible.count;
    size_t at = backwards ? 0 : count - 1;
    for (size_t i = 0; i < count; ++i) {
        if (w->focused && w->visible.items[i].control == w->focused) { at = i; break; }
    }
    for (size_t i = 0; i < count; ++i) {
        at = backwards ? (at ? at - 1 : count - 1) : (at + 1) % count;
        const BtrcWaylandPlacement *p = &w->visible.items[at];
        BtrcShimControl *c = p->control;
        if (c && (c->button || c->field || c->type == SLIDER || c->type == EXTERNAL || btrcWaylandSelectAvailable(c->select)) && !c->closed && c->enabled &&
            smaller(p->frame.x + p->frame.width, p->clip.x + p->clip.width) > larger(p->frame.x, p->clip.x) &&
            smaller(p->frame.y + p->frame.height, p->clip.y + p->clip.height) > larger(p->frame.y, p->clip.y)) { return c; }
    }
    return NULL;
}

void btrcWaylandFieldModelChanged(BtrcShimControl *control) {
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
        if (w->focused == control && w->native->textInput) { btrcWaylandUpdateTextInputs(w->native, false); }
    }
}

static BtrcShimWindow *editing(BtrcWaylandWindow *native) {
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
        if (w->native == native && w->focused && w->focused->field) { return w; }
    }
    return NULL;
}

bool btrcWaylandSceneEditContext(BtrcWaylandWindow *native, struct BtrcEditContext *context) {
    BtrcShimWindow *w = editing(native);
    return w && btrcWaylandFieldContext(w->focused->field, context);
}

bool btrcWaylandSceneDeleteAround(BtrcWaylandWindow *native, unsigned before, unsigned after) {
    BtrcShimWindow *w = editing(native);
    return !w || btrcWaylandFieldDeleteAround(w->focused->field, w, w->focused->id, before, after);
}

bool btrcWaylandSceneStandardEdit(BtrcShimWindow *window, int action) {
    if (!window || !window->focused || !window->focused->field) { return true; }
    return btrcWaylandFieldStandardEdit(window->focused->field, window, window->focused->id, action);
}

static bool controlKey(BtrcShimWindow *w, const BtrcShimEvent *e, bool *handled) {
    if (w->menu) { *handled = true; return btrcWaylandSelectKey(w->menu, e); }
    if (e->key == BTRC_SHIM_KEY_TAB && e->down) {
        BtrcShimControl *next = tabControl(w, (e->modifiers & BTRC_SHIM_MOD_SHIFT) != 0);
        if (next) { *handled = true; return setFocus(w, next); }
    }
    BtrcShimControl *button = w->focused;
    if (!button) { return true; }
    if (button->field) { return btrcWaylandFieldEvent(button->field, w, button->id, e, handled); }
    if (button->type == EXTERNAL) {
        if (button->externalMethods && button->externalMethods->key) {
            button->externalMethods->key(button->externalState, e->type, e->key, e->scancode, e->modifiers, e->repeat != 0);
            *handled = true;
        }
        return true;
    }
    if (button->select && (e->key == BTRC_SHIM_KEY_RETURN || e->key == BTRC_SHIM_KEY_KP_ENTER ||
                           e->key == BTRC_SHIM_KEY_SPACE || e->key == BTRC_SHIM_KEY_DOWN)) {
        *handled = true;
        if (!e->down || e->repeat) { return true; }
        for (size_t i = 0; i < w->visible.count; i++) {
            if (w->visible.items[i].control == button) { return btrcWaylandSelectOpen(button->select, w, w->visible.items[i].frame, btrcWaylandWindowDark(w)); }
        }
        return true;
    }
    if (button->type == SLIDER) {
        int action;
        switch (e->key) {
        case BTRC_SHIM_KEY_ESCAPE:
            if (w->rangeDrag != button || !e->down) { return true; }
            w->rangeDrag = NULL;
            *handled = true;
            return controlEvent(w, button, BTRC_SHIM_EVENT_CONTROL_SLIDER_CANCELLED);
        case BTRC_SHIM_KEY_LEFT: case BTRC_SHIM_KEY_DOWN: action = BTRC_SHIM_SLIDER_STEP_BACKWARD; break;
        case BTRC_SHIM_KEY_RIGHT: case BTRC_SHIM_KEY_UP: action = BTRC_SHIM_SLIDER_STEP_FORWARD; break;
        case BTRC_SHIM_KEY_HOME: action = BTRC_SHIM_SLIDER_START; break;
        case BTRC_SHIM_KEY_END: action = BTRC_SHIM_SLIDER_END; break;
        default:
            if (e->data1 == KEY_PAGEUP) { action = BTRC_SHIM_SLIDER_PAGE_FORWARD; }
            else if (e->data1 == KEY_PAGEDOWN) { action = BTRC_SHIM_SLIDER_PAGE_BACKWARD; }
            else { return true; }
        }
        *handled = true;
        return !e->down || btrcWaylandQueueEvent(w->native->display, (BtrcShimEvent){.type=BTRC_SHIM_EVENT_CONTROL_SLIDER_CHANGED,
            .window=e->window, .control=button->id, .data1=action, .value=button->slider.value});
    }
    if (button->type == BUTTON && button->button && button->buttonMethods && button->buttonMethods->onStepKey &&
        (e->key == BTRC_SHIM_KEY_LEFT || e->key == BTRC_SHIM_KEY_RIGHT)) {
        *handled = true;
        if (!e->down) { return true; }
        int delta = e->key == BTRC_SHIM_KEY_RIGHT ? 1 : -1;
        int chosen = button->buttonMethods->onStepKey(button->button, delta);
        if (chosen >= 0) {
            w->sceneDirty = true;
            return btrcWaylandQueueEvent(w->native->display, (BtrcShimEvent){.type=BTRC_SHIM_EVENT_CONTROL_ACTIVATED, .window=btrcShimWindowId(w), .control=button->id, .data1=chosen});
        }
        return true;
    }
    if (e->key == BTRC_SHIM_KEY_ESCAPE && w->pressed == button) {
        w->pressed = NULL;
        w->pressKey = 0;
    } else if (e->key == BTRC_SHIM_KEY_SPACE || e->key == BTRC_SHIM_KEY_RETURN || e->key == BTRC_SHIM_KEY_KP_ENTER) {
        if (e->down) {
            if (!e->repeat) { w->pressed = button; w->pressKey = e->key; }
        } else if (w->pressed == button && w->pressKey == e->key) {
            w->pressed = NULL;
            w->pressKey = 0;
            if (!controlEvent(w, button, BTRC_SHIM_EVENT_CONTROL_ACTIVATED)) { return false; }
        }
    } else { return true; }
    *handled = true;
    w->sceneDirty = true;
    return true;
}

static bool buttonPointer(BtrcShimWindow *w, BtrcShimControl *button, const BtrcWaylandPlacement *placement, const BtrcShimEvent *e, bool *handled) {
    bool changed = button != w->hovered;
    w->hovered = button;
    if (e->type == BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN && e->button == 1) {
        if (!setFocus(w, button)) { return false; }
        if (button) { w->pressed = button; w->pressKey = 0; *handled = changed = true; }
    } else if (e->type == BTRC_SHIM_EVENT_MOUSE_BUTTON_UP && e->button == 1 && w->pressed && !w->pressKey) {
        BtrcShimControl *pressed = w->pressed;
        w->pressed = NULL;
        if (button == pressed) {
            if (pressed->type == BUTTON && pressed->button && pressed->buttonMethods && pressed->buttonMethods->onActivateAt && placement) {
                int chosen = pressed->buttonMethods->onActivateAt(pressed->button, e->x - placement->frame.x, placement->frame.width);
                if (chosen >= 0) {
                    w->sceneDirty = true;
                    if (!btrcWaylandQueueEvent(w->native->display, (BtrcShimEvent){.type=BTRC_SHIM_EVENT_CONTROL_ACTIVATED, .window=btrcShimWindowId(w), .control=pressed->id, .data1=chosen})) { return false; }
                }
            } else if (!controlEvent(w, pressed, BTRC_SHIM_EVENT_CONTROL_ACTIVATED)) { return false; }
        }
        *handled = changed = true;
    } else if (e->type == BTRC_SHIM_EVENT_MOUSE_MOTION && w->pressed && !w->pressKey) { *handled = true; }
    if (changed) { w->sceneDirty = true; }
    return true;
}

bool btrcWaylandSceneInput(BtrcWaylandDisplay *display, const BtrcShimEvent *event, bool *handled) {
    unsigned type = event->type;
    bool cancel = type == BTRC_SHIM_EVENT_WINDOW_FOCUS_LOST || type == BTRC_SHIM_EVENT_WINDOW_HIDDEN;
    bool key = type == BTRC_SHIM_EVENT_KEY_DOWN || type == BTRC_SHIM_EVENT_KEY_UP;
    bool text = type == BTRC_SHIM_EVENT_TEXT_INPUT || type == BTRC_SHIM_EVENT_TEXT_EDITING;
    if (!cancel && !key && !text && type != BTRC_SHIM_EVENT_TOUCH && type != BTRC_SHIM_EVENT_WINDOW_MOUSE_ENTER && type != BTRC_SHIM_EVENT_WINDOW_MOUSE_LEAVE &&
        type != BTRC_SHIM_EVENT_MOUSE_MOTION && type != BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN &&
        type != BTRC_SHIM_EVENT_MOUSE_BUTTON_UP && type != BTRC_SHIM_EVENT_MOUSE_WHEEL) { return true; }
    BtrcShimWindow *w = btrcWaylandPlatformWindows();
    while (w && btrcShimWindowId(w) != event->window) { w = w->next; }
    if (!w) { return true; }
    if (!btrcWaylandApplicationMenuInput(w,event,handled)) return false;
    if (*handled || type==BTRC_SHIM_EVENT_TOUCH) return true;
    if (cancel || key) { dismissTooltip(w); }
    if (cancel && w->menu && !btrcWaylandSelectClose(w->menu, true, false)) { return false; }
    if (cancel) { w->rangeDrag = NULL; w->hovered = NULL; return setFocus(w, NULL); }
    if (key) { return controlKey(w, event, handled); }
    if (text) {
        BtrcShimControl *c = w->focused;
        if (c && c->type == EXTERNAL && type == BTRC_SHIM_EVENT_TEXT_INPUT) {
            if (c->externalMethods && c->externalMethods->text && event->text) {
                c->externalMethods->text(c->externalState, event->text);
                *handled = true;
            }
            return true;
        }
        return !c || !c->field || btrcWaylandFieldEvent(c->field, w, c->id, event, handled);
    }
    const BtrcWaylandPlacement *p = type == BTRC_SHIM_EVENT_WINDOW_MOUSE_LEAVE ? NULL : inputTarget(w, event->x, event->y);
    if (w->menu) {
        /* Same-client surfaces continue to receive pointer events during an
         * xdg grab. An outside press dismisses and consumes that press. */
        *handled = true;
        if (type == BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN) { return btrcWaylandSelectClose(w->menu, true, false); }
        return true;
    }
    if (p && p->control->select && type == BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN && event->button == 1) {
        dismissTooltip(w);
        *handled = true;
        return setFocus(w, p->control) && btrcWaylandSelectOpen(p->control->select, w, p->frame, btrcWaylandWindowDark(w));
    }
    if (type == BTRC_SHIM_EVENT_MOUSE_MOTION || type == BTRC_SHIM_EVENT_WINDOW_MOUSE_ENTER) {
        hoverTooltip(w, p ? p->control : NULL, event->x, event->y);
    } else { dismissTooltip(w); }
    if (p && p->control->type == EXTERNAL) {
        BtrcShimControl *c = p->control;
        double localX = event->x - p->frame.x;
        double localY = event->y - p->frame.y;
        if (type == BTRC_SHIM_EVENT_MOUSE_WHEEL) {
            if (c->externalMethods && c->externalMethods->scroll) {
                c->externalMethods->scroll(c->externalState, localX, localY, event->wheelX, event->wheelY, event->data1 != 0, event->modifiers);
            }
            *handled = true;
            return true;
        }
        if (type == BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN) {
            if (!setFocus(w, c)) { return false; }
            w->pressed = c;
            w->pressKey = 0;
        } else if (type == BTRC_SHIM_EVENT_MOUSE_BUTTON_UP && w->pressed == c) {
            w->pressed = NULL;
        }
        w->hovered = c;
        if (c->externalMethods && c->externalMethods->pointer) {
            c->externalMethods->pointer(c->externalState, type, localX, localY, event->button, event->modifiers);
        }
        *handled = true;
        return true;
    }
    if (p && p->control->field) {
        BtrcShimControl *c = p->control;
        if (type == BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN && event->button == 1) {
            if (!setFocus(w, c)) { return false; }
            w->pressed = c;
            btrcWaylandFieldPoint(c->field, event->x - p->frame.x, (event->modifiers & BTRC_SHIM_MOD_SHIFT) != 0);
        } else if (type == BTRC_SHIM_EVENT_MOUSE_MOTION && w->pressed == c) {
            btrcWaylandFieldPoint(c->field, event->x - p->frame.x, true);
        } else if (type == BTRC_SHIM_EVENT_MOUSE_BUTTON_UP && event->button == 1 && w->pressed == c) {
            w->pressed = NULL;
        } else { return true; }
        damageControl(w, c);
        btrcWaylandFieldModelChanged(c);
        *handled = true;
        return true;
    }
    if (p && p->control->type == SLIDER) {
        BtrcShimControl *control = p->control;
        unsigned change = BTRC_SHIM_SLIDER_JUMP;
        if (type == BTRC_SHIM_EVENT_MOUSE_WHEEL) {
            double delta = event->wheelY ? event->wheelY : event->wheelX;
            if (!delta) { return true; }
            change = delta > 0 ? BTRC_SHIM_SLIDER_STEP_FORWARD : BTRC_SHIM_SLIDER_STEP_BACKWARD;
        } else if (type == BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN && event->button == 1) {
            if (event->clicks >= 2u || (event->modifiers & BTRC_SHIM_MOD_ALT) != 0u) {
                if (!setFocus(w, control)) { return false; }
                *handled = true;
                return btrcWaylandQueueEvent(display, (BtrcShimEvent){.type=BTRC_SHIM_EVENT_CONTROL_SLIDER_CHANGED,
                    .window=event->window, .control=control->id, .data1=(int)BTRC_SHIM_SLIDER_RESET_DEFAULT, .value=control->slider.value});
            }
            if (!setFocus(w, control) || !controlEvent(w, control, BTRC_SHIM_EVENT_CONTROL_SLIDER_PRESSED)) { return false; }
            w->rangeDrag = control;
            double offset = event->x - btrcWaylandSliderCenter(&control->slider, p->frame);
            w->rangeAnchor = fabs(offset) <= 9 ? offset : 0;
        } else if (type == BTRC_SHIM_EVENT_MOUSE_BUTTON_UP && event->button == 1 && w->rangeDrag == control) {
            w->rangeDrag = NULL;
            *handled = true;
            return controlEvent(w, control, BTRC_SHIM_EVENT_CONTROL_SLIDER_RELEASED);
        } else if (w->rangeDrag != control || type != BTRC_SHIM_EVENT_MOUSE_MOTION) { return true; }
        *handled = true;
        double value = btrcWaylandSliderPosition(&control->slider, p->frame, event->x - w->rangeAnchor);
        return btrcWaylandQueueEvent(display, (BtrcShimEvent){.type=BTRC_SHIM_EVENT_CONTROL_SLIDER_CHANGED,
            .window=event->window, .control=control->id, .data1=(int)change, .value=value});
    }
    BtrcShimControl *button = p && p->control->button ? p->control : NULL;
    if (!buttonPointer(w, button, p, event, handled)) { return false; }
    if (*handled || !p || p->control->type != SCROLLBAR) { return true; }
    BtrcShimControl *bar = p->control;
    ScrollThumb thumb = scrollThumb(bar, p->frame);
    double position = bar->vertical ? event->y - p->frame.y : event->x - p->frame.x;
    double value;
    if (type == BTRC_SHIM_EVENT_MOUSE_WHEEL) {
        double delta = bar->vertical || !event->wheelX ? -event->wheelY : event->wheelX;
        if (!delta || !thumb.maximum) { return true; }
        value = bar->value + (event->data1 ? delta : delta * 48);
    } else {
        if (type == BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN && event->button == 1 && thumb.maximum) {
            w->rangeDrag = bar;
            w->rangeAnchor = position >= thumb.start && position < thumb.start + thumb.length
                ? position - thumb.start : thumb.length / 2;
        } else if (!w->rangeDrag) { return true; }
        if (type == BTRC_SHIM_EVENT_MOUSE_BUTTON_UP && event->button == 1) {
            w->rangeDrag = NULL;
        } else if (type != BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN && type != BTRC_SHIM_EVENT_MOUSE_MOTION) { return true; }
        value = thumb.travel ? thumb.maximum * (position - w->rangeAnchor - 2) / thumb.travel : 0;
    }
    *handled = true;
    value = larger(0, smaller(thumb.maximum, value));
    if (value == bar->value) { return true; }
    bar->value = value;
    btrcWaylandControlChanged(bar);
    return btrcWaylandQueueEvent(display, (BtrcShimEvent){.type = BTRC_SHIM_EVENT_CONTROL_SCROLLBAR_CHANGED,
        .window = event->window, .control = bar->id, .data1 = bar->vertical, .value = value});
}

static void scrollPixel(const BtrcShimControl *bar, BtrcWaylandRect frame, const ScrollThumb *thumb,
                        double px, double py, bool dark, unsigned char color[4]) {
    BtrcWaylandRect knob = bar->vertical
        ? (BtrcWaylandRect){frame.x + 2, frame.y + thumb->start, larger(0, frame.width - 4), thumb->length}
        : (BtrcWaylandRect){frame.x + thumb->start, frame.y + 2, thumb->length, larger(0, frame.height - 4)};
    unsigned char shade = dark ? 52 : 230;
    double radius = smaller(knob.width, knob.height) / 2;
    if (contains(knob, px, py) && rounded(knob, radius, px, py)) { shade = dark ? 157 : 104; }
    color[0] = color[1] = color[2] = shade;
    color[3] = 255;
}

static void spinnerPixel(const BtrcShimControl *c, BtrcWaylandRect frame, double px, double py, unsigned phase, bool dark, unsigned char color[4]) {
    const double turn = 6.283185307179586;
    double dx = px - frame.x - frame.width / 2, dy = py - frame.y - frame.height / 2;
    double radius = frame.width / 2, distance = sqrt(dx*dx + dy*dy);
    double sector = (atan2(dy, dx) / turn + 1) * 12;
    unsigned index = (unsigned)floor(sector + 0.5);
    double shape = smaller(smaller(radius - distance, distance - radius * 0.47), 1 - fabs(sector - floor(sector + 0.5)) * 3);
    unsigned char spokeAlpha = (unsigned char)(larger(0, smaller(1, shape)) * (48 + 18 * ((index + 12 - phase) % 12)));
    if (c->hasSpinnerColor) {
        color[0] = c->spinnerColor[0];
        color[1] = c->spinnerColor[1];
        color[2] = c->spinnerColor[2];
        color[3] = (unsigned char)(((unsigned)spokeAlpha * c->spinnerColor[3] + 127u) / 255u);
    } else {
        color[0] = color[1] = color[2] = dark ? 245 : 40;
        color[3] = spokeAlpha;
    }
}

void btrcWaylandPaintPixel(const BtrcWaylandControlCanvas *canvas, int x, int y, const unsigned char color[4]) {
    if (x < 0 || y < 0 || x >= canvas->width || y >= canvas->height) { return; }
    double px = (x + 0.5) / canvas->scale, py = (y + 0.5) / canvas->scale;
    if (contains(canvas->frame, px, py) && contains(canvas->clip, px, py)) {
        over(canvas->rgba + ((size_t)y * canvas->width + x) * 4, color);
    }
}

static BtrcWaylandRect intersection(BtrcWaylandRect a, BtrcWaylandRect b) {
    double left = larger(a.x, b.x), top = larger(a.y, b.y);
    double right = smaller(a.x + a.width, b.x + b.width), bottom = smaller(a.y + a.height, b.y + b.height);
    return (BtrcWaylandRect){left, top, larger(0, right - left), larger(0, bottom - top)};
}

/* Paint one placement into the pixels whose centers lie in `area` too. Every
 * pixel's colour depends only on where it is, so painting an area paints
 * exactly what painting the whole window paints there. */
/* Whether coverage() and insideRounded() answer this pixel by their fast
 * paths: then it is wholly inside the fill and its border. For one row the
 * pixels this holds for are one run, since each condition bounds x on both
 * sides. */
static inline bool fillInterior(BtrcWaylandRect frame, double radius, bool border, BtrcWaylandRect inner, double innerRadius,
                         double px, double py, double scale) {
    double edge = 1.0 / 64;
    double left = px + (0.5 / 4 - 0.5) / scale, right = px + (3.5 / 4 - 0.5) / scale;
    double top = py + (0.5 / 4 - 0.5) / scale, bottom = py + (3.5 / 4 - 0.5) / scale;
    if (radius > 0) {
        double band = radius + edge;
        if (!(left >= frame.x + edge && right <= frame.x + frame.width - edge &&
              top >= frame.y + edge && bottom <= frame.y + frame.height - edge &&
              ((left >= frame.x + band && right <= frame.x + frame.width - band) ||
               (top >= frame.y + band && bottom <= frame.y + frame.height - band)))) { return false; }
    }
    if (!border) { return true; }
    double band = innerRadius + edge;
    return inner.width > 0.0 && inner.height > 0.0 &&
           px >= inner.x + edge && px <= inner.x + inner.width - edge && py >= inner.y + edge && py <= inner.y + inner.height - edge &&
           ((px >= inner.x + band && px <= inner.x + inner.width - band) || (py >= inner.y + band && py <= inner.y + inner.height - band));
}

/* A fill's colour at an edge pixel depends only on the pixel's coverage and
 * whether it lies inside the border, so each is worked out once a draw. */
typedef struct {
    bool known[17][2];
    unsigned char color[17][2][4];
} FillColors;

static inline void fillPixel(const BtrcShimControl *c, BtrcWaylandRect frame, double radius, bool border, BtrcWaylandRect inner,
                      double innerRadius, double px, double py, double scale, FillColors *colors, unsigned char *dst) {
    unsigned cov = coverage(frame, radius, px, py, scale);
    int inInner = border && cov > 0 && inner.width > 0.0 && inner.height > 0.0 && insideRounded(inner, innerRadius, px, py);
    unsigned char *color = colors->color[cov][inInner];
    if (!colors->known[cov][inInner]) {
        colors->known[cov][inInner] = true;
        memcpy(color, c->color, 4);
        color[3] = (unsigned char)((color[3] * cov + 8) / 16);
        if (border && cov > 0 && !inInner) {
            unsigned char bc[4] = {c->borderColor[0], c->borderColor[1], c->borderColor[2], (unsigned char)((c->borderColor[3] * cov + 8) / 16)};
            over(color, bc);
        }
    }
    over(dst, color);
}

/* A fill's pixels from its edges inward on each row, then its interior run
 * in one colour: what painting each pixel draws, without testing each. */
static void drawFill(const BtrcShimControl *c, BtrcWaylandRect frame, double radius, unsigned char *pixels, int width,
                     double scale, int left, int top, int right, int bottom) {
    bool border = c->borderWidth > 0.0 && c->borderColor[3] > 0;
    double bw = c->borderWidth;
    BtrcWaylandRect inner = {frame.x + bw, frame.y + bw, larger(0.0, frame.width - 2.0 * bw), larger(0.0, frame.height - 2.0 * bw)};
    double innerRadius = larger(0.0, radius - bw);
    unsigned char solid[4];
    FillColors colors;
    memset(colors.known, 0, sizeof colors.known);
    memcpy(solid, c->color, 4);
    solid[3] = (unsigned char)((solid[3] * 16 + 8) / 16);
    double edge = 1.0 / 64;
    for (int y = top; y < bottom; y++) {
        unsigned char *row = pixels + (size_t)y * width * 4;
        double py = (y + 0.5) / scale;
        int x = left;
        /* fillInterior's tests of the row alone: a row that fails them has
         * no interior pixel. */
        double rowTop = py + (0.5 / 4 - 0.5) / scale, rowBottom = py + (3.5 / 4 - 0.5) / scale;
        bool open = (radius <= 0 || (rowTop >= frame.y + edge && rowBottom <= frame.y + frame.height - edge)) &&
                    (!border || (inner.width > 0.0 && inner.height > 0.0 && py >= inner.y + edge && py <= inner.y + inner.height - edge));
        if (!open) {
            for (; x < right; x++) {
                fillPixel(c, frame, radius, border, inner, innerRadius, (x + 0.5) / scale, py, scale, &colors, row + (size_t)x * 4);
            }
            continue;
        }
        for (; x < right && !fillInterior(frame, radius, border, inner, innerRadius, (x + 0.5) / scale, py, scale); x++) {
            fillPixel(c, frame, radius, border, inner, innerRadius, (x + 0.5) / scale, py, scale, &colors, row + (size_t)x * 4);
        }
        int end = right;
        while (end > x && !fillInterior(frame, radius, border, inner, innerRadius, (end - 1 + 0.5) / scale, py, scale)) {
            end--;
            fillPixel(c, frame, radius, border, inner, innerRadius, (end + 0.5) / scale, py, scale, &colors, row + (size_t)end * 4);
        }
        blendSpan(row + (size_t)x * 4, end - x, solid);
    }
}

static void draw(BtrcShimWindow *window, const BtrcWaylandPlacement *placement, unsigned char *pixels, int width, int height,
                 double scale, BtrcWaylandRect area) {
    BtrcWaylandPlacement clipped = {placement->control, placement->frame, intersection(placement->clip, area)};
    const BtrcWaylandPlacement *p = &clipped;
    BtrcShimControl *c = p->control;
    if (c && (c->closed || c->type == MATERIAL || (c->type == PICTURE && !c->image))) { return; }
    BtrcWaylandRect frame = p->frame;
    if (frame.width <= 0 || frame.height <= 0 || p->clip.width <= 0 || p->clip.height <= 0) { return; }
    if (!(smaller(frame.x + frame.width, p->clip.x + p->clip.width) > larger(frame.x, p->clip.x) &&
          smaller(frame.y + frame.height, p->clip.y + p->clip.height) > larger(frame.y, p->clip.y))) { return; }
    if (c && (c->type == DRAWN || c->type == EXTERNAL)) {
        int bw = (int)floor(frame.width * scale + 0.5);
        int bh = (int)floor(frame.height * scale + 0.5);
        size_t bytes;
        if (!pixelSize(bw, bh, &bytes)) { return; }
        int sw = bw, sh = bh;
        const unsigned char *buf = NULL;
        unsigned char *owned = NULL;
        if (c->type == DRAWN) {
            buf = c->drawnMethods->pixels(c->drawnState, bw, bh, scale);
        } else if (webSnapshots && webSnapshots->methods == c->externalMethods) {
            buf = webSnapshots->borrow(c->externalState, &sw, &sh);
            if (!buf || !pixelSize(sw, sh, &bytes)) { return; }
        } else if (c->externalMethods && c->externalMethods->paint) {
            owned = calloc(1, bytes);
            if (owned && c->externalMethods->paint(c->externalState, owned, (size_t)bw * 4, bw, bh)) { buf = owned; }
        }
        if (!buf) { free(owned); return; }
        int left = bound(larger(frame.x, p->clip.x), scale, width);
        int top = bound(larger(frame.y, p->clip.y), scale, height);
        int right = bound(smaller(frame.x + frame.width, p->clip.x + p->clip.width), scale, width);
        int bottom = bound(smaller(frame.y + frame.height, p->clip.y + p->clip.height), scale, height);
        int originX = (int)floor(frame.x * scale + 0.5);
        int originY = (int)floor(frame.y * scale + 0.5);
        /* During resize the last snapshot may still have the old size.
         * Match the engine's nearest-neighbor paint, only inside the clip. */
        for (int y = top; y < bottom; y++) {
            int sy = y - originY;
            if (sy < 0 || sy >= bh) { continue; }
            if (sh != bh) { sy = (int)((long long)sy * sh / bh); }
            const unsigned char *row = buf + (size_t)sy * sw * 4;
            for (int x = left; x < right; x++) {
                int sx = x - originX;
                if (sx < 0 || sx >= bw) { continue; }
                if (sw != bw) { sx = (int)((long long)sx * sw / bw); }
                over(pixels + ((size_t)y * width + x) * 4, row + (size_t)sx * 4);
            }
        }
        free(owned);
        return;
    }
    if (c && (c->button || c->field || c->label || c->select || c->type == SLIDER)) {
        BtrcWaylandControlCanvas canvas = {.rgba=pixels, .width=width, .height=height, .scale=scale,
            .frame=frame, .clip=p->clip, .dark=btrcWaylandWindowDark(window), .enabled=c->enabled, .focused=window->focused==c,
            .pressed=window->pressed==c && (window->pressKey || window->hovered==c), .hovered=window->hovered==c};
        if (c->button) { c->buttonMethods->paint(c->button, &canvas); }
        else if (c->field) { btrcWaylandFieldPaint(c->field, &canvas); }
        else if (c->label) { btrcWaylandLabelPaint(c->label, &canvas); }
        else if (c->select) { btrcWaylandSelectPaint(c->select, &canvas); }
        else { btrcWaylandSliderPaint(&c->slider, &canvas); }
        return;
    }
    double fit = 1;
    unsigned phase = 0;
    ScrollThumb thumb = {0};
    if (c && c->type == SCROLLBAR) { thumb = scrollThumb(c, frame); }
    if (c && c->type == LEVEL) {
        double h = smaller(frame.height, LEVEL_HEIGHT);
        frame.y += (frame.height - h) / 2;
        frame.height = h;
    } else if (c && c->type == SPINNER) {
        if (!c->running) { return; }
        double size = smaller(smaller(frame.width, frame.height), SPINNER_SIZE);
        frame.x += (frame.width - size) / 2;
        frame.y += (frame.height - size) / 2;
        frame.width = frame.height = size;
        phase = (unsigned)((btrcWaylandMilliseconds() / FRAME_MS) % 12);
    }
    if (c && c->type == PICTURE) { fit = fitPicture(&frame, c); }
    int left = bound(larger(frame.x, p->clip.x), scale, width);
    int top = bound(larger(frame.y, p->clip.y), scale, height);
    int right = bound(smaller(frame.x + frame.width, p->clip.x + p->clip.width), scale, width);
    int bottom = bound(smaller(frame.y + frame.height, p->clip.y + p->clip.height), scale, height);
    if (c && c->type == PICTURE && drawAlignedPicture(c, frame, fit, scale, pixels, width, left, top, right, bottom)) { return; }
    double radius = c ? smaller(c->radius, smaller(frame.width, frame.height) / 2) : 0;
    if (c && c->type == FILL) {
        drawFill(c, frame, radius, pixels, width, scale, left, top, right, bottom);
        return;
    }
    for (int y = top; y < bottom; y++) {
        for (int x = left; x < right; x++) {
            unsigned char *dst = pixels + ((size_t)y * width + x) * 4;
            if (!c) { memset(dst, 0, 4); continue; }
            double px = (x + 0.5) / scale, py = (y + 0.5) / scale;
            unsigned char color[4];
            if (c->type == LEVEL) { levelPixel(c, frame, px, py, btrcWaylandWindowDark(window), color); }
            else if (c->type == SCROLLBAR) { scrollPixel(c, frame, &thumb, px, py, btrcWaylandWindowDark(window), color); }
            else if (c->type == SPINNER) { spinnerPixel(c, frame, px, py, phase, btrcWaylandWindowDark(window), color); }
            else {
                double ox = c->cropActive ? c->cropX * (double)c->width : 0.0;
                double oy = c->cropActive ? c->cropY * (double)c->height : 0.0;
                sample(c, ox + (px - frame.x) / fit - 0.5, oy + (py - frame.y) / fit - 0.5, color);
            }
            over(dst, color);
        }
    }
}

static BtrcWaylandRect pixelArea(int left, int top, int right, int bottom, double scale) {
    return (BtrcWaylandRect){left / scale, top / scale, (right - left) / scale, (bottom - top) / scale};
}

/* A picture whose pixels a capture source holds: on screen it is a child
 * surface above the window. */
static bool captured(const BtrcWaylandPlacement *p) {
    const BtrcShimControl *c = p->control;
    return c && c->type == PICTURE && !c->closed && !c->image && c->capture;
}

/* One captured picture and where the scene places it. */
typedef struct {
    const BtrcWaylandPlacement *placement;
    BtrcWaylandCapturedPicture shot;
} Captured;

static void drawShot(BtrcShimWindow *window, const Captured *item, unsigned char *pixels, int width, int height, double scale, BtrcWaylandRect area) {
    BtrcShimControl stand = *item->placement->control;
    stand.image = item->shot.pixels;
    stand.stride = item->shot.stride;
    stand.width = item->shot.width;
    stand.height = item->shot.height;
    stand.layout = item->shot.layout;
    BtrcWaylandPlacement placement = *item->placement;
    placement.control = &stand;
    draw(window, &placement, pixels, width, height, scale, area);
}

/* Reads every captured picture, then draws them over the controls in the
 * compositor's order. False when a source fails. */
static bool drawCapturedPictures(BtrcShimWindow *window, unsigned char *pixels, int width, int height, double scale, BtrcWaylandRect area) {
    size_t count = 0;
    for (size_t i = 0; i < window->visible.count; i++) { count += captured(&window->visible.items[i]); }
    if (!count) { return true; }
    Captured *items = calloc(count, sizeof *items);
    if (!items) { return false; }
    size_t taken = 0;
    bool ok = true;
    for (size_t i = 0; i < window->visible.count && ok; i++) {
        const BtrcWaylandPlacement *p = &window->visible.items[i];
        if (!captured(p)) { continue; }
        BtrcShimControl *c = p->control;
        BtrcWaylandCapturedPicture shot = {0};
        enum BtrcWaylandCaptureResult result = c->capture(c->captureOwner, &shot);
        if (result == BTRC_WL_CAPTURE_FAILED) { free(shot.pixels); ok = false; }
        else if (result == BTRC_WL_CAPTURE_PIXELS && shot.pixels && shot.width > 0 && shot.height > 0) {
            /* Insertion keeps equal keys in the scene's order. */
            size_t at = taken++;
            while (at > 0 && items[at - 1].shot.stacking > shot.stacking) { items[at] = items[at - 1]; at--; }
            items[at] = (Captured){p, shot};
        } else { free(shot.pixels); }
    }
    for (size_t i = 0; i < taken; i++) {
        if (ok) { drawShot(window, &items[i], pixels, width, height, scale, area); }
        free(items[i].shot.pixels);
    }
    free(items);
    return ok;
}

static bool drawControls(BtrcShimWindow *window, unsigned char *rgba, int width, int height, bool capture) {
    size_t size;
    if (!rgba || !pixelSize(width, height, &size)) { return false; }
    if (!window->visible.count) { return true; }
    unsigned char *overlay = calloc(1, size);
    if (!overlay) { return false; }
    double scale = btrcWaylandWindowPixelDensity(window->native);
    BtrcWaylandRect area = pixelArea(0, 0, width, height, scale);
    for (size_t i = 0; i < window->visible.count; i++) {
        if (!capture || !captured(&window->visible.items[i])) { draw(window, &window->visible.items[i], overlay, width, height, scale, area); }
    }
    bool drawn = !capture || drawCapturedPictures(window, overlay, width, height, scale, area);
    if (drawn) {
        for (size_t i = 0; i < size; i += 4) { over(rgba + i, overlay + i); }
    }
    free(overlay);
    return drawn;
}

/* Every caller outside this file draws a capture. */
bool btrcShimWindowDrawControls(BtrcShimWindow *window, unsigned char *rgba, int width, int height) {
    return drawControls(window, rgba, width, height, true);
}

/* Whether a placement paints every pixel of an area in one opaque colour:
 * an opaque fill whose interior, as drawFill finds it pixel by pixel, holds
 * the area, and whose frame and clip bound it as draw() finds them. The
 * tests hold for the area's outermost pixels, so for every pixel. */
static bool coversArea(const BtrcWaylandPlacement *p, int left, int top, int right, int bottom, double scale) {
    return fillsArea(p, left, top, right, bottom, scale, true);
}

/* The same test for a fill of any opacity: it paints the area one colour. */
static bool fillsArea(const BtrcWaylandPlacement *p, int left, int top, int right, int bottom, double scale, bool opaque) {
    const BtrcShimControl *c = p->control;
    if (!c || c->closed || c->type != FILL || (opaque && c->color[3] != 255)) { return false; }
    BtrcWaylandRect frame = p->frame, clip = p->clip;
    if (!(frame.width > 0 && frame.height > 0 && clip.width > 0 && clip.height > 0)) { return false; }
    if (bound(larger(frame.x, clip.x), scale, INT_MAX) > left || bound(larger(frame.y, clip.y), scale, INT_MAX) > top ||
        bound(smaller(frame.x + frame.width, clip.x + clip.width), scale, INT_MAX) < right ||
        bound(smaller(frame.y + frame.height, clip.y + clip.height), scale, INT_MAX) < bottom) { return false; }
    double edge = 1.0 / 64, radius = smaller(c->radius, smaller(frame.width, frame.height) / 2);
    double pl = (left + 0.5) / scale, pr = (right - 1 + 0.5) / scale, pt = (top + 0.5) / scale, pb = (bottom - 1 + 0.5) / scale;
    if (radius > 0) {
        double sl = pl + (0.5 / 4 - 0.5) / scale, sr = pr + (3.5 / 4 - 0.5) / scale;
        double st = pt + (0.5 / 4 - 0.5) / scale, sb = pb + (3.5 / 4 - 0.5) / scale, band = radius + edge;
        if (!(sl >= frame.x + edge && sr <= frame.x + frame.width - edge && st >= frame.y + edge && sb <= frame.y + frame.height - edge &&
              ((sl >= frame.x + band && sr <= frame.x + frame.width - band) ||
               (st >= frame.y + band && sb <= frame.y + frame.height - band)))) { return false; }
    }
    if (!(c->borderWidth > 0.0 && c->borderColor[3] > 0)) { return true; }
    double bw = c->borderWidth;
    BtrcWaylandRect inner = {frame.x + bw, frame.y + bw, larger(0.0, frame.width - 2.0 * bw), larger(0.0, frame.height - 2.0 * bw)};
    double band = larger(0.0, radius - bw) + edge;
    return inner.width > 0.0 && inner.height > 0.0 &&
           pl >= inner.x + edge && pr <= inner.x + inner.width - edge && pt >= inner.y + edge && pb <= inner.y + inner.height - edge &&
           ((pl >= inner.x + band && pr <= inner.x + inner.width - band) || (pt >= inner.y + band && pb <= inner.y + inner.height - band));
}

/* The controls' layer over the window's background, premultiplied, in the
 * damaged area only. What lies under the topmost placement that covers the
 * area in one opaque colour cannot show, so drawing starts there. */
static void compose(BtrcShimWindow *window, int left, int top, int right, int bottom, double scale) {
    int width = window->frameWidth, height = window->frameHeight;
    unsigned char *layer = window->layer;
    size_t start = 0;
    unsigned char cover[4] = {0, 0, 0, 0};
    for (size_t i = window->visible.count; i-- > 0;) {
        if (coversArea(&window->visible.items[i], left, top, right, bottom, scale)) {
            memcpy(cover, window->visible.items[i].control->color, 4);
            start = i + 1;
            break;
        }
    }
    for (int y = top; y < bottom; y++) {
        unsigned char *row = layer + ((size_t)y * width + left) * 4;
        if (start) { blendSpan(row, right - left, cover); }
        else { memset(row, 0, (size_t)(right - left) * 4); }
    }
    BtrcWaylandRect area = pixelArea(left, top, right, bottom, scale);
    for (size_t i = start; i < window->visible.count; i++) { draw(window, &window->visible.items[i], layer, width, height, scale, area); }
    const unsigned char *background = window->background && window->backgroundWidth == width && window->backgroundHeight == height
        ? window->background : NULL;
    for (int y = top; y < bottom; y++) {
        size_t row = (size_t)y * width;
        const unsigned char *src = layer + row * 4;
        uint32_t *out = window->frame + row;
        /* Over anything, an opaque pixel is itself: a row of them is only
         * reordered, RGBA bytes to ARGB words. */
#if SCENE_LITTLE_ENDIAN
        uint32_t all = 0xff000000u;
        for (int x = left; x < right; x++) { uint32_t v; memcpy(&v, src + (size_t)x * 4, 4); all &= v; }
        if (all >> 24 == 255) {
            for (int x = left; x < right; x++) {
                uint32_t v;
                memcpy(&v, src + (size_t)x * 4, 4);
                out[x] = (v & 0xff00ff00u) | (v & 0xffu) << 16 | (v >> 16 & 0xffu);
            }
            continue;
        }
#endif
        for (int x = left; x < right; x++) {
            const unsigned char *s = src + (size_t)x * 4;
            if (s[3] == 255) { out[x] = 0xff000000u | (uint32_t)s[0] << 16 | (uint32_t)s[1] << 8 | s[2]; continue; }
            unsigned char pixel[4] = {0, 0, 0, 0};
            if (background) { memcpy(pixel, background + (row + x) * 4, 4); }
            over(pixel, s);
            unsigned r = pixel[0], g = pixel[1], b = pixel[2], a = pixel[3];
            out[x] = a == 255 ? 0xff000000u | r << 16 | g << 8 | b
                              : a << 24 | ((r*a+127)/255) << 16 | ((g*a+127)/255) << 8 | ((b*a+127)/255);
        }
    }
}

/* What a control looks like depends on whether it is focused, hovered or
 * pressed; damage the controls whose look may differ from the last present. */
static void damageInteraction(BtrcShimWindow *w) {
    if (w->focused == w->paintedFocused && w->hovered == w->paintedHovered &&
        w->pressed == w->paintedPressed && w->pressKey == w->paintedPressKey) { return; }
    damageControl(w, w->paintedFocused);
    damageControl(w, w->focused);
    damageControl(w, w->paintedHovered);
    damageControl(w, w->hovered);
    damageControl(w, w->paintedPressed);
    damageControl(w, w->pressed);
}

bool btrcWaylandScenePresent(BtrcShimWindow *window) {
    int width = btrcWaylandWindowPixelWidth(window->native);
    int height = btrcWaylandWindowPixelHeight(window->native);
    double scale = btrcWaylandWindowPixelDensity(window->native);
    bool dark = btrcWaylandWindowDark(window);
    size_t size;
    if (!pixelSize(width, height, &size)) { return false; }
    unsigned serial = 0;
    uint32_t *frame = btrcWaylandWindowCanvas(window->native, width, height, &serial);
    if (!frame) { return false; }
    /* Resized at the same scale, the window's new pixels start as its old
     * frame where both sizes overlap: placements that did not change paint
     * the same there, so only the new area and what changed are drawn. */
    int keptWidth = 0, keptHeight = 0;
    bool kept = window->frame && serial != window->frameSerial && window->frameScale == scale && sameEvenBackground(window, width, height) &&
                btrcWaylandWindowCanvasKept(window->native, serial, window->frameSerial, &keptWidth, &keptHeight);
    if (!window->layer || window->frameWidth != width || window->frameHeight != height) {
        size_t capacity = btrcWaylandFrameCapacity(window->layerCapacity, size);
        if (capacity != window->layerCapacity) {
            unsigned char *layer = malloc(capacity);
            if (!layer) { return false; }
            free(window->layer);
            window->layer = layer;
            window->layerCapacity = capacity;
        }
        window->frameWidth = width;
        window->frameHeight = height;
        if (!kept) { window->damageAll = true; }
    }
    if (frame != window->frame || serial != window->frameSerial || window->frameScale != scale) {
        window->frame = frame;
        window->frameSerial = serial;
        window->frameScale = scale;
        if (kept) {
            damagePixels(window, keptWidth, 0, width, height);
            damagePixels(window, 0, keptHeight, keptWidth, height);
            window->moved.count = 0;
        } else {
            window->damageAll = true;
        }
    }
    if (dark != window->frameDark || !window->native->pixels) { window->damageAll = true; }
    /* A background shown where none was, or none where one was: the rows a
     * shown background changes damage themselves (btrcShimWindowShowPicture). */
    enum SceneBackground background = backgroundKind(window, width, height);
    if ((background == BACKGROUND_NONE) != (window->paintedBackground == BACKGROUND_NONE)) { window->damageAll = true; }
    damageInteraction(window);
    BtrcWaylandDamage damage = {.count = 0};
    if (window->damageAll) {
        btrcWaylandDamageAdd(&damage, 0, 0, width, height);
        /* The menu bar follows the theme too. */
        if (dark != window->frameDark) { ++window->native->barSerial; }
    } else {
        for (int i = 0; i < window->damage.count; i++) {
            BtrcWaylandPixelRect r = window->damage.rects[i];
            btrcWaylandDamageAdd(&damage, r.left > 0 ? r.left : 0, r.top > 0 ? r.top : 0,
                                 r.right < width ? r.right : width, r.bottom < height ? r.bottom : height);
        }
    }
    bool ok = true;
    /* Scrolled areas are presented as they were moved. */
    BtrcWaylandDamage shown = damage;
    if (!window->damageAll) {
        for (int i = 0; i < window->moved.count; i++) {
            BtrcWaylandPixelRect r = window->moved.rects[i];
            btrcWaylandDamageAdd(&shown, r.left, r.top, r.right < width ? r.right : width, r.bottom < height ? r.bottom : height);
        }
    }
    if (shown.count) {
        for (int i = 0; i < damage.count; i++) {
            BtrcWaylandPixelRect r = damage.rects[i];
            compose(window, r.left, r.top, r.right, r.bottom, scale);
        }
        ok = btrcWaylandWindowPaintDamage(window->native, window->frame, width, height, (size_t)width * 4, &shown);
        if (ok) { window->presentedAt = btrcWaylandMilliseconds(); }
    }
    if (ok) {
        window->sceneDirty = false;
        window->damageAll = false;
        window->damage.count = 0;
        window->moved.count = 0;
        window->frameDark = dark;
        window->paintedBackground = (int)background;
        memcpy(window->paintedColor, window->backgroundColor, 4);
        window->paintedFocused = window->focused;
        window->paintedHovered = window->hovered;
        window->paintedPressed = window->pressed;
        window->paintedPressKey = window->pressKey;
    }
    return ok;
}

static void presentOrDefer(BtrcShimWindow *window) {
    if (window->native->batchDepth > 0) { window->native->batchScenePending = true; }
    else { btrcWaylandScenePresent(window); }
}

/* A native spinner animates on the event loop even while BTRC is waiting
 * for input. Hidden windows and stopped controls leave no timer behind. */
int btrcWaylandSceneAdvance(int timeout) {
    long long now = btrcWaylandMilliseconds();
    bool sleeping = timeout != 0;
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
        if (!btrcWaylandWindowMapped(w->native) || btrcShimWindowIsMinimized(w)) { dismissTooltip(w); continue; }
        if (w->tooltipTarget && w->tooltipAt) {
            long long left = w->tooltipAt - now;
            if (left <= 0) {
                w->tooltipAt = 0;
                btrcWaylandShowTooltip(w->native, w->tooltipTarget->tooltip, (int)w->tooltipX, (int)w->tooltipY, btrcWaylandWindowDark(w));
            } else if (timeout < 0 || left < timeout) { timeout = (int)left; }
        }
        bool animating = false, due = now >= w->animationAt;
        for (size_t i = 0; i < w->visible.count; i++) {
            const BtrcWaylandPlacement *p = &w->visible.items[i];
            const BtrcShimControl *c = p->control;
            if (!c || c->closed || !c->running || p->clip.width <= 0 || p->clip.height <= 0) { continue; }
            animating = true;
            if (due) { damagePlacement(w, p); }
        }
        if (animating) {
            if (due) { w->animationAt = now + FRAME_MS - now % FRAME_MS; }
            int left = (int)(w->animationAt - now);
            if (timeout < 0 || left < timeout) { timeout = left; }
        }
        /* Many setters can assemble a single control in one application
         * turn. Present their final state once before sleeping for input.
         * While the application still has work this turn (it polls), its
         * own render presents the scene, so an intermediate state waits a
         * display frame before it is presented here. */
        if (w->sceneDirty && (sleeping || now - w->presentedAt >= FRAME_INTERVAL_MS)) { btrcWaylandScenePresent(w); }
    }
    return timeout;
}

/* A one-pixel shift compares each pixel with its neighbour. */
static bool uniformPicture(const unsigned char *rgba, size_t size) {
    return size == 4 || memcmp(rgba, rgba + 4, size - 4) == 0;
}

/* A solid background needs only one pixel from the caller. Keep its RGBA
 * bytes available to readers of the window, filling just the new tail on
 * growth. The same colour has the same byte sequence at any stride. */
static bool replaceBackground(BtrcShimWindow *window, int width, int height, size_t size, const unsigned char *rgba, bool uniform) {
    bool sameColor = window->background && window->backgroundUniform && uniform && memcmp(window->backgroundColor, rgba, 4) == 0;
    size_t capacity = btrcWaylandFrameCapacity(window->backgroundCapacity, size);
    if (capacity != window->backgroundCapacity) {
        unsigned char *background = realloc(window->background, capacity);
        if (!background) { return false; }
        window->background = background;
        window->backgroundCapacity = capacity;
    }
    size_t kept = sameColor ? (size_t)window->backgroundWidth * window->backgroundHeight * 4 : 0;
    if (!uniform) { memcpy(window->background, rgba, size); }
    else if (size > kept) { storeColor(window->background + kept, size - kept, rgba); }
    window->backgroundWidth = width;
    window->backgroundHeight = height;
    window->backgroundUniform = uniform;
    memcpy(window->backgroundColor, rgba, 4);
    if (sameColor) { window->sceneDirty = true; } else { btrcWaylandSceneDamageAll(window); }
    presentOrDefer(window);
    return true;
}

bool btrcShimWindowShowColor(BtrcShimWindow *window, int width, int height, int red, int green, int blue, int alpha) {
    size_t size;
    if (!window || !pixelSize(width, height, &size) || (unsigned)(red | green | blue | alpha) > 255u) { return false; }
    const unsigned char color[4] = {(unsigned char)red, (unsigned char)green, (unsigned char)blue, (unsigned char)alpha};
    return replaceBackground(window, width, height, size, color, true);
}

void btrcShimWindowShowPicture(BtrcShimWindow *window, const unsigned char *rgba, int width, int height) {
    size_t size;
    if (!rgba) {
        if (window->background) { btrcWaylandSceneDamageAll(window); }
        free(window->background);
        window->background = NULL;
        window->backgroundCapacity = 0;
        window->backgroundWidth = window->backgroundHeight = 0;
        presentOrDefer(window);
        return;
    }
    if (!pixelSize(width, height, &size)) { return; }
    if (window->background && window->backgroundWidth == width && window->backgroundHeight == height) {
        /* The same picture again damages only the rows that changed. */
        size_t stride = (size_t)width * 4;
        int first = -1, last = -1;
        for (int y = 0; y < height; y++) {
            if (memcmp(window->background + (size_t)y * stride, rgba + (size_t)y * stride, stride)) {
                if (first < 0) { first = y; }
                last = y;
            }
        }
        if (first >= 0) {
            memcpy(window->background + (size_t)first * stride, rgba + (size_t)first * stride, (size_t)(last + 1 - first) * stride);
            window->backgroundUniform = uniformPicture(rgba, size);
            memcpy(window->backgroundColor, rgba, 4);
            double scale = btrcWaylandWindowPixelDensity(window->native);
            if (window->frame && window->frameWidth == width && window->frameHeight == height && window->frameScale == scale) {
                damagePixels(window, 0, first, width, last + 1);
            } else {
                btrcWaylandSceneDamageAll(window);
            }
        }
        presentOrDefer(window);
        return;
    }
    (void)replaceBackground(window, width, height, size, rgba, uniformPicture(rgba, size));
}

/* Ordered scene placements contain decorative paint as well as semantic controls. */
extern const char *btrcWaylandButtonAccessibleName(BtrcWaylandButton *);
extern const char *btrcWaylandLabelAccessibleName(BtrcWaylandLabel *);

void btrcWaylandDescribeField(BtrcWaylandAccessible *out, const BtrcWaylandTextField *field);

/* Numeric roles and state bits are the AT-SPI wire ABI. */
static unsigned accessibleRole(enum ControlType type) {
    switch (type) {
    case LABEL: return 29;
    case BUTTON: return 43;
    case TEXT_FIELD: return 79;
    case LEVEL: return 103;
    case SPINNER: return 42;
    case SCROLLBAR: return 48;
    case SLIDER: return 51;
    default: return 0;
    }
}

bool btrcWaylandAccessibleChild(unsigned window, int index, BtrcWaylandAccessible *out) {
    if (index < 0 || !out) { return false; }
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
        if (!w->native->visible) { continue; }
        unsigned wid = btrcShimWindowId(w);
        BtrcWaylandWindow *modal = w->native->display->modalWindow;
        bool enabled = !modal || w->native == modal;
        unsigned state = (1u << 25) | (1u << 30); // AT-SPI showing, visible
        if (!window) {
            if (index-- != 0) { continue; }
            *out = (BtrcWaylandAccessible){.window=wid, .role=w->native == modal ? 16u : 23u, .state=state | (w->native->activated ? (1u << 1) : 0u) | (enabled ? (1u<<8) | (1u<<24) : 0u) | (w->native == modal ? (1u<<16) : 0u),
                .name=w->native->title, .description="", .width=btrcShimWindowWidth(w), .height=btrcShimWindowHeight(w)};
            return true;
        }
        if (window != wid) { continue; }
        for (size_t i = 0; i < w->visible.count; ++i) {
            BtrcWaylandPlacement *p = &w->visible.items[i];
            BtrcShimControl *c = p->control;
            if (!c || c->closed || !accessibleRole(c->type)) { continue; }
            if (index-- != 0) { continue; }
            if (enabled && c->enabled) { state |= (1u << 8) | (1u << 24); }
            if (enabled && (c->type == BUTTON || c->type == TEXT_FIELD || c->type == SLIDER) && c->enabled) { state |= 1u << 11; }
            if (enabled && w->focused == c) { state |= 1u << 12; }
            const char *name = (c->accessibleLabel && *c->accessibleLabel)
                ? c->accessibleLabel
                : (c->type == BUTTON ? btrcWaylandButtonAccessibleName(c->button) : c->label ? btrcWaylandLabelAccessibleName(c->label) : "");
            *out = (BtrcWaylandAccessible){.window=wid, .control=c->id, .role=accessibleRole(c->type),
                .state=state, .name=name,
                .description=c->tooltip ? c->tooltip : "", .x=(int)p->frame.x, .y=(int)p->frame.y,
                .width=(int)p->frame.width, .height=(int)p->frame.height};
            if (c->type == LEVEL) {
                out->maximum = 1.0; out->value = c->value;
                out->state |= 1u << 14; out->stateHigh |= 1u << (43 - 32); /* horizontal, read-only */
            } else if (c->type == SPINNER && c->running) {
                out->state |= 1u << 3; out->stateHigh |= 1u; /* busy, indeterminate */
            } else if (c->type == SCROLLBAR) {
                out->maximum = larger(0, c->content - c->viewport); out->value = c->value; out->increment = 48.0;
                out->state |= 1u << (c->vertical ? 29 : 14);
            } else if (c->type == SLIDER) {
                out->minimum = c->slider.minimum; out->maximum = c->slider.maximum;
                out->increment = c->slider.step; out->value = c->slider.value; out->state |= 1u << 14;
            }
            if (c->field) {
                out->state |= 1u << 26;  /* single line */
                if (enabled && c->enabled) { out->state |= 1u << 7; } /* editable */
                btrcWaylandDescribeField(out, c->field);
            }
            return true;
        }
    }
    return false;
}

BtrcShimControl *btrcWaylandAccessibleControl(unsigned window, unsigned control, bool vertical, BtrcShimWindow **owner) {
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) {
        if (!w->native->visible || btrcShimWindowId(w) != window) { continue; }
        if (w->native->display->modalWindow && w->native->display->modalWindow != w->native) { return NULL; }
        for (size_t i = 0; i < w->visible.count; ++i) {
            BtrcShimControl *c = w->visible.items[i].control;
            if (c && c->id == control && c->enabled && !c->closed && (c->type != SCROLLBAR || c->vertical == vertical)) {
                *owner = w;
                return c;
            }
        }
    }
    return NULL;
}

bool btrcWaylandAccessibleAction(unsigned window, unsigned control, bool focusOnly) {
    BtrcShimWindow *w = NULL;
    BtrcShimControl *c = btrcWaylandAccessibleControl(window, control, false, &w);
    if (!c || (c->type != BUTTON && !(focusOnly && (c->type == TEXT_FIELD || c->type == SLIDER)))) { return false; }
    return setFocus(w, c) && (focusOnly || controlEvent(w, c, BTRC_SHIM_EVENT_CONTROL_ACTIVATED));
}

bool btrcWaylandAccessibleValuePending(void) {
    BtrcShimWindow *window = btrcWaylandPlatformWindows();
    return window && window->native->display->accessibilityValuePending;
}

bool btrcWaylandAccessibleSetValue(unsigned window, unsigned control, bool vertical, double value) {
    BtrcShimWindow *w = NULL;
    BtrcShimControl *c = btrcWaylandAccessibleControl(window, control, vertical, &w);
    if (!c || !isfinite(value) || w->native->display->accessibilityValuePending) { return false; }
    /* data2 marks this value change for completion in btrcWaylandDisplayPop. */
    BtrcShimEvent event = {.window=window, .control=control, .value=value, .data2=1};
    if (c->type == SLIDER) {
        if (value < c->slider.minimum || value > c->slider.maximum) { return false; }
        event.type = BTRC_SHIM_EVENT_CONTROL_SLIDER_CHANGED;
        event.data1 = BTRC_SHIM_SLIDER_ASSISTIVE_VALUE;
    } else if (c->type == SCROLLBAR) {
        if (value < 0 || value > c->content - c->viewport) { return false; }
        event.type = BTRC_SHIM_EVENT_CONTROL_SCROLLBAR_CHANGED;
        event.data1 = c->vertical;
    } else { return false; }
    if (!btrcWaylandQueueEvent(w->native->display, event)) { return false; }
    w->native->display->accessibilityValuePending = true;
    return true;
}
