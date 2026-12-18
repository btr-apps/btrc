/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
/* Wayland control storage, callback tables and shared image leases. */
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

static bool darkTheme = true;
static const BtrcEmbeddedWebSnapshots *webSnapshots;

void btrcEmbeddedWebRegisterSnapshots(const BtrcEmbeddedWebSnapshots *snapshots) {
    if (!webSnapshots && snapshots && snapshots->methods && snapshots->borrow) { webSnapshots = snapshots; }
}

static unsigned long long accessibilityRevision = 1;
void btrcWaylandAccessibilityChanged(void) { ++accessibilityRevision; }
unsigned long long btrcWaylandAccessibilityRevision(void) { return accessibilityRevision; }

struct BtrcShimControl {
    int type;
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

static void sceneRelease(BtrcShimControl *control) {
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
}

extern const char *btrcWaylandButtonAccessibleName(BtrcWaylandButton *);
extern const char *btrcWaylandLabelAccessibleName(BtrcWaylandLabel *);

void btrcWaylandDescribeField(BtrcWaylandAccessible *out, const BtrcWaylandTextField *field);

bool btrcWaylandSceneDark(void) { return darkTheme; }
static bool sceneLittleEndian(void) { return SCENE_LITTLE_ENDIAN; }
static bool sceneFinite(double value) { return isfinite(value); }
static int scenePageKey(int code) { return code == KEY_PAGEUP ? 1 : code == KEY_PAGEDOWN ? -1 : 0; }
static bool sceneRgba(const BtrcShimControl *c) { return c->layout == BTRC_WL_RGBA; }
static bool sceneXrgb(const BtrcShimControl *c) { return c->layout == BTRC_WL_DRM_XRGB; }

static void scenePlaceExternal(BtrcShimControl *c, int x, int y, int width, int height, bool visible, double scale) {
    if (c->externalMethods && c->externalMethods->place) {
        c->externalMethods->place(c->externalState, x, y, width, height, visible, scale);
    }
}

static void sceneFocusExternal(BtrcShimControl *c, bool focused) {
    if (c->externalMethods && c->externalMethods->focus) {
        c->externalMethods->focus(c->externalState, focused);
    }
}

static bool sceneKeyExternal(BtrcShimControl *c, const BtrcShimEvent *e) {
    if (!c->externalMethods || !c->externalMethods->key) { return false; }
    c->externalMethods->key(c->externalState, e->type, e->key, e->scancode, e->modifiers, e->repeat != 0);
    return true;
}

static bool sceneTextExternal(BtrcShimControl *c, const char *text) {
    if (!c->externalMethods || !c->externalMethods->text || !text) { return false; }
    c->externalMethods->text(c->externalState, text);
    return true;
}

static void sceneScrollExternal(BtrcShimControl *c, const BtrcShimEvent *e, double x, double y) {
    if (c->externalMethods && c->externalMethods->scroll) {
        c->externalMethods->scroll(c->externalState, x, y, e->wheelX, e->wheelY, e->data1 != 0, e->modifiers);
    }
}

static void scenePointExternal(BtrcShimControl *c, const BtrcShimEvent *e, double x, double y) {
    if (c->externalMethods && c->externalMethods->pointer) {
        c->externalMethods->pointer(c->externalState, e->type, x, y, e->button, e->modifiers);
    }
}

static int sceneButtonMeasure(BtrcShimControl *c, bool horizontal, int width) {
    return c->buttonMethods->measure(c->button, horizontal, width);
}

static void sceneButtonFont(BtrcShimControl *c, double size, bool bold) {
    c->buttonMethods->setFont(c->button, size, bold);
}

static void sceneButtonPaint(BtrcShimControl *c, const BtrcWaylandControlCanvas *canvas) {
    c->buttonMethods->paint(c->button, canvas);
}

static bool sceneButtonActivate(BtrcShimControl *c, int *data) {
    if (!c->buttonMethods || !c->buttonMethods->onActivate) { return false; }
    *data = c->buttonMethods->onActivate(c->button);
    return true;
}

static bool sceneButtonCanStep(BtrcShimControl *c) {
    return c->buttonMethods && c->buttonMethods->onStepKey;
}

static int sceneButtonStep(BtrcShimControl *c, int delta) {
    return c->buttonMethods->onStepKey(c->button, delta);
}

static bool sceneButtonActivateAt(BtrcShimControl *c, double x, double width, int *chosen) {
    if (!c->buttonMethods || !c->buttonMethods->onActivateAt) { return false; }
    *chosen = c->buttonMethods->onActivateAt(c->button, x, width);
    return true;
}

static const unsigned char *sceneSnapshot(BtrcShimControl *c, int *width, int *height, double scale,
                                          size_t bytes, unsigned char **owned) {
    if (c->drawnMethods) { return c->drawnMethods->pixels(c->drawnState, *width, *height, scale); }
    if (webSnapshots && webSnapshots->methods == c->externalMethods) {
        return webSnapshots->borrow(c->externalState, width, height);
    }
    if (!c->externalMethods || !c->externalMethods->paint) { return NULL; }
    *owned = calloc(1, bytes);
    return *owned && c->externalMethods->paint(c->externalState, *owned, (size_t)*width * 4, *width, *height)
        ? *owned : NULL;
}

static bool sceneCaptureAvailable(const BtrcShimControl *c) { return c->capture != NULL; }

static int sceneCapture(BtrcShimControl *c, BtrcWaylandCapturedPicture *shot) {
    enum BtrcWaylandCaptureResult result = c->capture(c->captureOwner, shot);
    return result == BTRC_WL_CAPTURE_FAILED ? -1 : result == BTRC_WL_CAPTURE_PIXELS;
}

#include "ScenePolicy.generated.h"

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

void btrcShimSetDarkAppearance(bool dark) {
    if (darkTheme == dark) { return; }
    darkTheme = dark;
    for (BtrcShimWindow *w = btrcWaylandPlatformWindows(); w; w = w->next) { w->sceneDirty = true; }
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

void btrcWaylandPaintPixel(const BtrcWaylandControlCanvas *canvas, int x, int y, const unsigned char color[4]) {
    scenePaintPixel(canvas->rgba, canvas->width, canvas->height, canvas->scale,
                    canvas->frame, canvas->clip, x, y, color);
}
