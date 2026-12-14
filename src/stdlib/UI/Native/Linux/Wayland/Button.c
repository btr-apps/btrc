#include "../../Shim/ShimBuiltinNames.h"
#include "ControlText.h"

#include <limits.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum ShapeKind { LINE, TRIANGLE, RECTANGLE, CIRCLE };
typedef struct {
    enum ShapeKind kind;
    double x, y, a, b, c, d, stroke;
} Shape;

typedef struct {
    BtrcWaylandControlText label;
    char *symbol;
    bool enabled;
} BtrcWaylandSegment;

struct BtrcWaylandButton {
    BtrcWaylandControlText title;
    double fontSize, side;
    bool bold;
    Shape *shapes;
    size_t count, capacity;
    bool centered, bordered, selected, transparent, isSwitch, isSegmented;
    int role;
    BtrcWaylandSegment *segments;
    size_t segmentCount, segmentCapacity;
    int selectedSegment;
};

static char *copyString(const char *src) {
    if (!src) { src = ""; }
    size_t len = strlen(src);
    char *out = malloc(len + 1u);
    if (out) { memcpy(out, src, len + 1u); }
    return out;
}

static void freeSegments(BtrcWaylandButton *button) {
    for (size_t i = 0; i < button->segmentCount; i++) {
        btrcWaylandFreeControlText(&button->segments[i].label);
        free(button->segments[i].symbol);
    }
    free(button->segments);
    button->segments = NULL;
    button->segmentCount = 0;
    button->segmentCapacity = 0;
    button->selectedSegment = -1;
}

static void destroy(BtrcWaylandButton *button) {
    btrcWaylandFreeControlText(&button->title);
    free(button->shapes);
    freeSegments(button);
    free(button);
}

/* The GTK box reserves ten points at each horizontal end, five vertically.
 * Removing the frame preserves that content allocation. */
static int measure(BtrcWaylandButton *button, bool horizontal, int forWidth) {
    (void)forWidth;
    if (button->isSwitch) { return horizontal ? 40 : 24; }
    if (button->isSegmented) {
        if (button->segmentCount == 0) { return horizontal ? 64 : 34; }
        double totalWidth = 4.0;
        double maxHeight = 0.0;
        for (size_t i = 0; i < button->segmentCount; i++) {
            BtrcSystemTextRun *run = btrcWaylandLayoutControlText(&button->segments[i].label, button->fontSize, button->bold, 1, 0,
                                                                 BTRC_TEXT_UNBOUNDED);
            double w = run ? btrcSystemTextAdvance(run) : 0.0;
            double h = run ? btrcSystemTextLineHeight(run) : 0.0;
            if (button->segments[i].symbol && button->segments[i].symbol[0] != '\0') { w += 16.0; }
            totalWidth += fmax(44.0, ceil(w) + 24.0);
            if (h > maxHeight) { maxHeight = h; }
        }
        double natural = horizontal ? totalWidth : fmax(34.0, ceil(maxHeight) + 12.0);
        return natural < INT_MAX ? (int)natural : INT_MAX;
    }
    BtrcSystemTextRun *run = btrcWaylandLayoutControlText(&button->title, button->fontSize, button->bold, 1, 0,
                                                         BTRC_TEXT_UNBOUNDED);
    double width = button->side, height = button->side;
    if (run) {
        width += btrcSystemTextAdvance(run) + (button->side > 0 ? 6 : 0);
        height = fmax(height, btrcSystemTextLineHeight(run));
    }
    double natural = horizontal ? fmax(36, ceil(width) + 20) : fmax(34, ceil(height) + 10);
    return natural < INT_MAX ? (int)natural : INT_MAX;
}

static double rectangleDistance(double x, double y, double w, double h, double radius) {
    double r = fmin(radius, fmin(w, h) / 2);
    double dx = fabs(x - w/2) - (w/2 - r), dy = fabs(y - h/2) - (h/2 - r);
    if (dx <= 0 || dy <= 0) { return fmax(dx, dy) - r; }
    return hypot(dx, dy) - r;
}

static bool covered(const Shape *s, double x, double y) {
    double dx = x - s->x, dy = y - s->y;
    if (s->kind == LINE) {
        double vx = s->a - s->x, vy = s->b - s->y, square = vx*vx + vy*vy;
        double t = square ? fmax(0, fmin(1, (dx*vx + dy*vy) / square)) : 0;
        return hypot(dx - t*vx, dy - t*vy) <= s->stroke/2;
    }
    if (s->kind == TRIANGLE) {
        double a = (s->a - s->x)*dy - (s->b - s->y)*dx;
        double b = (s->c - s->a)*(y - s->b) - (s->d - s->b)*(x - s->a);
        double c = (s->x - s->c)*(y - s->d) - (s->y - s->d)*(x - s->c);
        return (a >= 0 && b >= 0 && c >= 0) || (a <= 0 && b <= 0 && c <= 0);
    }
    double d = s->kind == CIRCLE ? hypot(dx, dy) - s->a : rectangleDistance(dx, dy, s->a, s->b, s->c);
    return s->stroke > 0 ? fabs(d) <= s->stroke/2 : d <= 0;
}

static BtrcWaylandRect bounds(const Shape *s, double x, double y) {
    double x0, y0, x1, y1;
    if (s->kind == RECTANGLE) {
        x0 = s->x; y0 = s->y; x1 = x0 + s->a; y1 = y0 + s->b;
    } else if (s->kind == CIRCLE) {
        x0 = s->x - s->a; x1 = s->x + s->a; y0 = s->y - s->a; y1 = s->y + s->a;
    } else {
        x0 = fmin(s->x, s->a); y0 = fmin(s->y, s->b); x1 = fmax(s->x, s->a); y1 = fmax(s->y, s->b);
        if (s->kind == TRIANGLE) {
            x0 = fmin(x0, s->c); y0 = fmin(y0, s->d); x1 = fmax(x1, s->c); y1 = fmax(y1, s->d);
        }
    }
    return (BtrcWaylandRect){x+x0-s->stroke/2, y+y0-s->stroke/2, x1-x0+s->stroke, y1-y0+s->stroke};
}

static int bound(double value, int size) {
    return value > 0 ? (value < size ? (int)value : size) : 0;
}

/* Draw one clipped primitive. Sample its coverage in logical coordinates,
 * keeping the same radius and stroke width on integer and fractional scales. */
static void paintShape(const BtrcWaylandControlCanvas *canvas, const Shape *shape,
                       BtrcWaylandRect area, double originX, double originY, const unsigned char *color) {
    BtrcWaylandRect clip = canvas->clip;
    BtrcWaylandRect extent = bounds(shape, originX, originY);
    double right = fmin(area.x + area.width, extent.x + extent.width);
    double bottom = fmin(area.y + area.height, extent.y + extent.height);
    area.x = fmax(area.x, extent.x);
    area.y = fmax(area.y, extent.y);
    area.width = right - area.x;
    area.height = bottom - area.y;
    double scale = canvas->scale;
    int x0 = bound(floor(fmax(area.x, clip.x)*scale), canvas->width);
    int y0 = bound(floor(fmax(area.y, clip.y)*scale), canvas->height);
    int x1 = bound(ceil(fmin(area.x+area.width, clip.x+clip.width)*scale), canvas->width);
    int y1 = bound(ceil(fmin(area.y+area.height, clip.y+clip.height)*scale), canvas->height);
    for (int y=y0; y<y1; y++) for (int x=x0; x<x1; x++) {
        unsigned count = 0;
        /* Most pixels of a large button are wholly inside its background or
         * outside its outline. Only rasterize individual samples at edges. */
        bool full = x/scale >= area.x && (x+1)/scale <= right && y/scale >= area.y && (y+1)/scale <= bottom;
        if (full && shape->kind == RECTANGLE) {
            double distance = rectangleDistance((x+.5)/scale-originX-shape->x, (y+.5)/scale-originY-shape->y,
                                                shape->a, shape->b, shape->c);
            if (shape->stroke > 0) { distance = fabs(distance) - shape->stroke/2; }
            if (distance >= .71/scale) { continue; }
            if (distance <= -.71/scale) {
                btrcWaylandPaintPixel(canvas, x, y, color);
                continue;
            }
        }
        for (int j=0; j<4; j++) for (int i=0; i<4; i++) {
            double px = (x + (i+.5)/4)/scale, py = (y + (j+.5)/4)/scale;
            count += px >= area.x && px < area.x+area.width && py >= area.y && py < area.y+area.height &&
                covered(shape, px-originX, py-originY);
        }
        if (count) {
            unsigned char shade[4] = {color[0], color[1], color[2], (unsigned char)((color[3]*count+8)/16)};
            btrcWaylandPaintPixel(canvas, x, y, shade);
        }
    }
}

static void paint(BtrcWaylandButton *button, const BtrcWaylandControlCanvas *canvas) {
    BtrcWaylandRect frame = canvas->frame;
    if (button->transparent || frame.width <= 0 || frame.height <= 0) { return; }
    if (button->isSwitch) {
        double trackH = fmin(22.0, frame.height - 2.0);
        double trackW = fmin(38.0, frame.width - 2.0);
        if (trackH < 10.0) { trackH = frame.height; }
        if (trackW < trackH) { trackW = trackH; }
        double tx = (frame.width - trackW) * 0.5;
        double ty = (frame.height - trackH) * 0.5;
        double radius = trackH * 0.5;
        unsigned char track[4];
        if (button->selected) {
            track[0] = canvas->pressed ? 40 : 52;
            track[1] = canvas->pressed ? 168 : 199;
            track[2] = canvas->pressed ? 74 : 89;
            track[3] = canvas->enabled ? 255 : 130;
        } else {
            unsigned char base = canvas->dark ? (canvas->hovered ? 92 : 76) : (canvas->hovered ? 182 : 196);
            track[0] = base; track[1] = base; track[2] = base; track[3] = canvas->enabled ? 255 : 130;
        }
        Shape pill = {RECTANGLE, tx, ty, trackW, trackH, radius, 0, 0};
        paintShape(canvas, &pill, frame, frame.x, frame.y, track);
        if (canvas->focused && canvas->enabled) {
            const unsigned char focus[4] = {53, 132, 228, 255};
            Shape ring = {RECTANGLE, tx - 1.5, ty - 1.5, trackW + 3.0, trackH + 3.0, radius + 1.5, 0, 2.0};
            paintShape(canvas, &ring, frame, frame.x, frame.y, focus);
        }
        double pad = 2.0;
        double knobR = fmax(3.0, radius - pad);
        double knobCx = button->selected ? (tx + trackW - pad - knobR) : (tx + pad + knobR);
        double knobCy = ty + radius;
        unsigned char knob[4] = {255, 255, 255, canvas->enabled ? 255 : 185};
        Shape circle = {CIRCLE, knobCx, knobCy, knobR, 0, 0, 0, 0};
        paintShape(canvas, &circle, frame, frame.x, frame.y, knob);
        return;
    }
    if (button->isSegmented) {
        unsigned char trackTone = canvas->dark ? 44 : 226;
        unsigned char track[4] = {trackTone, trackTone, trackTone, canvas->enabled ? 255 : 145};
        Shape outer = {RECTANGLE, 0.5, 0.5, fmax(0.0, frame.width - 1.0), fmax(0.0, frame.height - 1.0), 6.0, 0, 0};
        paintShape(canvas, &outer, frame, frame.x, frame.y, track);
        unsigned char borderInk = canvas->dark ? 245 : 42;
        unsigned char borderColor[4] = {borderInk, borderInk, borderInk, canvas->enabled ? 48 : 28};
        outer.stroke = 1.0;
        paintShape(canvas, &outer, frame, frame.x, frame.y, borderColor);
        if (canvas->focused && canvas->enabled && frame.width > 6.0 && frame.height > 6.0) {
            const unsigned char focus[4] = {53, 132, 228, 255};
            Shape ring = {RECTANGLE, 1.5, 1.5, frame.width - 3.0, frame.height - 3.0, 5.0, 0, 2.0};
            paintShape(canvas, &ring, frame, frame.x, frame.y, focus);
        }
        if (button->segmentCount > 0) {
            double segW = frame.width / (double)button->segmentCount;
            for (size_t i = 0; i < button->segmentCount; i++) {
                double sx = (double)i * segW;
                bool active = (int)i == button->selectedSegment;
                bool segEnabled = canvas->enabled && button->segments[i].enabled;
                if (active) {
                    unsigned char pill[4];
                    if (canvas->dark) {
                        pill[0] = 84; pill[1] = 84; pill[2] = 90;
                    } else {
                        pill[0] = 255; pill[1] = 255; pill[2] = 255;
                    }
                    pill[3] = segEnabled ? 255 : 155;
                    Shape pillBox = {RECTANGLE, sx + 2.0, 2.0, fmax(0.0, segW - 4.0), fmax(0.0, frame.height - 4.0), 4.5, 0, 0};
                    paintShape(canvas, &pillBox, frame, frame.x, frame.y, pill);
                } else if (i > 0 && (int)(i - 1) != button->selectedSegment) {
                    unsigned char div[4] = {borderInk, borderInk, borderInk, canvas->enabled ? 42 : 24};
                    Shape line = {LINE, sx, 6.0, sx, fmax(6.0, frame.height - 6.0), 0, 0, 1.0};
                    paintShape(canvas, &line, frame, frame.x, frame.y, div);
                }
                BtrcSystemTextRun *run = btrcWaylandLayoutControlText(&button->segments[i].label, button->fontSize, button->bold,
                                                                     canvas->scale, 0, BTRC_TEXT_UNBOUNDED);
                if (run) {
                    unsigned char textInk = canvas->dark ? 245 : 32;
                    unsigned char textColor[4] = {textInk, textInk, textInk, segEnabled ? 255 : 110};
                    double adv = btrcSystemTextAdvance(run);
                    double tx = frame.x + sx + (segW - adv) * 0.5;
                    double baseline = frame.y + (frame.height + btrcSystemTextAscent(run) - btrcSystemTextDescent(run)) * 0.5;
                    btrcWaylandPaintTextRun(canvas, run, tx, baseline, textColor);
                }
            }
        }
        return;
    }
    unsigned char ink = canvas->dark ? 245 : 42;
    unsigned char color[4] = {ink, ink, ink, canvas->enabled ? 255 : 115};
    bool drawBackground = button->role == 1 || button->role == 2 ||
        (button->role == 3 ? (button->selected || canvas->pressed || canvas->hovered)
                           : (button->bordered || button->selected || canvas->pressed || canvas->hovered));
    if (drawBackground) {
        unsigned char fill[4];
        if (button->role == 1) {
            unsigned char r = canvas->pressed ? 36 : (canvas->hovered ? 70 : 53);
            unsigned char g = canvas->pressed ? 105 : (canvas->hovered ? 148 : 132);
            unsigned char b = canvas->pressed ? 196 : (canvas->hovered ? 240 : 228);
            fill[0] = r; fill[1] = g; fill[2] = b; fill[3] = canvas->enabled ? 255 : 145;
            color[0] = 255; color[1] = 255; color[2] = 255;
        } else if (button->role == 2) {
            unsigned char r = canvas->pressed ? 185 : (canvas->hovered ? 235 : 215);
            unsigned char g = canvas->pressed ? 42 : (canvas->hovered ? 72 : 58);
            unsigned char b = canvas->pressed ? 38 : (canvas->hovered ? 66 : 52);
            fill[0] = r; fill[1] = g; fill[2] = b; fill[3] = canvas->enabled ? 255 : 145;
            color[0] = 255; color[1] = 255; color[2] = 255;
        } else {
            unsigned char tone = canvas->dark ? 58 : 242;
            if (canvas->hovered) { tone = canvas->dark ? 68 : 249; }
            if (canvas->pressed || button->selected) { tone = canvas->dark ? 80 : 210; }
            fill[0] = tone; fill[1] = tone; fill[2] = tone; fill[3] = canvas->enabled ? 255 : 145;
        }
        Shape box = {RECTANGLE, .5, .5, fmax(0,frame.width-1), fmax(0,frame.height-1), 5, 0, 0};
        paintShape(canvas, &box, frame, frame.x, frame.y, fill);
        if (button->bordered && button->role == 0) {
            unsigned char stroke[4] = {ink, ink, ink, canvas->enabled ? 65 : 35};
            box.stroke = 1;
            paintShape(canvas, &box, frame, frame.x, frame.y, stroke);
        }
    }
    if (canvas->focused && canvas->enabled && frame.width > 6 && frame.height > 6) {
        const unsigned char focus[4] = {53, 132, 228, 255};
        Shape ring = {RECTANGLE, 2, 2, frame.width-4, frame.height-4, 4, 0, 2};
        paintShape(canvas, &ring, frame, frame.x, frame.y, focus);
    }
    BtrcSystemTextRun *title = btrcWaylandLayoutControlText(&button->title, button->fontSize, button->bold,
                                                           canvas->scale, 0, BTRC_TEXT_UNBOUNDED);
    double gap = title && button->side > 0 ? 6 : 0;
    double contentWidth = button->side + gap + (title ? btrcSystemTextAdvance(title) : 0);
    double x = frame.x + (button->centered ? (frame.width-contentWidth)/2 : 10);
    double y = frame.y + (frame.height-button->side)/2;
    double left = fmax(x,frame.x), top = fmax(y,frame.y);
    BtrcWaylandRect region = {left, top, fmin(x+button->side,frame.x+frame.width)-left,
                                         fmin(y+button->side,frame.y+frame.height)-top};
    for (size_t i=0; i<button->count; i++) {
        paintShape(canvas, &button->shapes[i], region, x, y, color);
    }
    if (title) {
        /* GtkLabel in a button uses a single line and clips, without
         * inserting an ellipsis. Center the line's typographic extents. */
        double baseline = frame.y + (frame.height + btrcSystemTextAscent(title) - btrcSystemTextDescent(title)) / 2;
        btrcWaylandPaintTextRun(canvas, title, x + button->side + gap, baseline, color);
    }
}

/* Keep the existing vector geometry usable when the host changes the font
 * before ShimButton publishes a fresh symbol in the same turn. */
static void setFont(BtrcWaylandButton *button, double size, bool bold) {
    if (!(size > 0 && size <= 512)) { return; }
    button->fontSize = size;
    button->bold = bold;
    if (!(button->side > 0)) { return; }
    double side = ceil(size * 1.15), ratio = side / button->side;
    for (size_t i = 0; i < button->count; i++) {
        Shape *shape = &button->shapes[i];
        shape->x *= ratio;
        shape->y *= ratio;
        shape->a *= ratio;
        shape->b *= ratio;
        shape->c *= ratio;
        shape->d *= ratio;
        shape->stroke *= ratio;
    }
    button->side = side;
}

/* Any UTF-8 title is accepted. One the system text provider cannot lay
 * out now (no usable desktop font) measures and draws empty. */
BtrcShimControl *btrcShimButtonCreate(unsigned id, const char *title) {
    static const BtrcWaylandButtonMethods methods = {destroy, measure, paint, setFont, NULL, NULL, NULL};
    if (!title) { return NULL; }
    BtrcWaylandButton *button = calloc(1, sizeof *button);
    if (!button) { return NULL; }
    button->centered = button->bordered = true;
    button->fontSize = 13;
    if (!btrcWaylandSetControlText(&button->title, title)) {
        destroy(button);
        return NULL;
    }
    if (*title) { btrcWaylandLayoutControlText(&button->title, button->fontSize, false, 1, 0, BTRC_TEXT_UNBOUNDED); }
    return btrcWaylandAdoptButton(id, button, &methods);
}

void btrcShimButtonSetTitle(BtrcShimControl *control, const char *value) {
    BtrcWaylandButton *button = btrcWaylandButtonState(control);
    if (button && btrcWaylandSetControlText(&button->title, value)) { btrcWaylandControlChanged(control); }
}

void btrcShimButtonBeginSymbol(BtrcShimControl *control, double side) {
    BtrcWaylandButton *button = btrcWaylandButtonState(control);
    if (!button || !isfinite(side) || side < 0 || side > 1024) { return; }
    button->count = 0;
    button->side = side;
    btrcWaylandControlChanged(control);
}

static void append(BtrcShimControl *control, Shape shape) {
    BtrcWaylandButton *button = btrcWaylandButtonState(control);
    if (!button || !isfinite(shape.x) || !isfinite(shape.y) || !isfinite(shape.a) || !isfinite(shape.b) ||
        !isfinite(shape.c) || !isfinite(shape.d) || !isfinite(shape.stroke)) { return; }
    if (button->count == button->capacity) {
        if (button->capacity > SIZE_MAX / sizeof(Shape) / 2) { return; }
        size_t capacity = button->capacity ? button->capacity*2 : 8;
        Shape *next = realloc(button->shapes, capacity * sizeof *next);
        if (!next) { return; }
        button->shapes = next;
        button->capacity = capacity;
    }
    button->shapes[button->count++] = shape;
    btrcWaylandControlChanged(control);
}

void btrcShimButtonSymbolLine(BtrcShimControl *c, double x, double y, double x2, double y2, double width) {
    if (width > 0) { append(c, (Shape){LINE, x, y, x2, y2, 0, 0, width}); }
}
void btrcShimButtonSymbolTriangle(BtrcShimControl *c, double x, double y, double x2, double y2, double x3, double y3) {
    if ((x2-x)*(y3-y) != (y2-y)*(x3-x)) { append(c, (Shape){TRIANGLE, x, y, x2, y2, x3, y3, 0}); }
}
void btrcShimButtonSymbolRectangle(BtrcShimControl *c, double x, double y, double width, double height, double radius, double stroke) {
    if (width > 0 && height > 0 && radius >= 0 && stroke >= 0) { append(c, (Shape){RECTANGLE, x, y, width, height, radius, 0, stroke}); }
}
void btrcShimButtonSymbolCircle(BtrcShimControl *c, double x, double y, double radius, double stroke) {
    if (radius > 0 && stroke >= 0) { append(c, (Shape){CIRCLE, x, y, radius, 0, 0, 0, stroke}); }
}

void btrcShimButtonSetCentered(BtrcShimControl *c, bool value) {
    BtrcWaylandButton *b = btrcWaylandButtonState(c);
    if (b && b->centered != value) { b->centered = value; btrcWaylandControlChanged(c); }
}
void btrcShimButtonSetBordered(BtrcShimControl *c, bool value) {
    BtrcWaylandButton *b = btrcWaylandButtonState(c);
    if (b && b->bordered != value) { b->bordered = value; btrcWaylandControlChanged(c); }
}
void btrcShimButtonSetSelected(BtrcShimControl *c, bool value) {
    BtrcWaylandButton *b = btrcWaylandButtonState(c);
    if (b && b->selected != value) { b->selected = value; btrcWaylandControlChanged(c); }
}
void btrcShimButtonSetTransparent(BtrcShimControl *c, bool value) {
    BtrcWaylandButton *b = btrcWaylandButtonState(c);
    if (b && b->transparent != value) { b->transparent = value; btrcWaylandControlChanged(c); }
}
void btrcShimButtonSetRole(BtrcShimControl *c, int role) {
    BtrcWaylandButton *b = btrcWaylandButtonState(c);
    int clamped = role >= 0 && role <= 3 ? role : 0;
    if (b && b->role != clamped) { b->role = clamped; btrcWaylandControlChanged(c); }
}

const char *btrcWaylandButtonAccessibleName(BtrcWaylandButton *item) { return item->title.value; }

static int switchActivate(BtrcWaylandButton *button) {
    button->selected = !button->selected;
    return button->selected ? 1 : 0;
}

BtrcShimControl *btrcShimSwitchCreate(unsigned int id, bool on) {
    static const BtrcWaylandButtonMethods switchMethods = {destroy, measure, paint, setFont, switchActivate, NULL, NULL};
    BtrcWaylandButton *button = calloc(1, sizeof *button);
    if (!button) { return NULL; }
    button->isSwitch = true;
    button->selected = on;
    button->fontSize = 13;
    return btrcWaylandAdoptButton(id, button, &switchMethods);
}

void btrcShimSwitchSet(BtrcShimControl *control, bool on) {
    BtrcWaylandButton *button = btrcWaylandButtonState(control);
    if (button && button->selected != on) {
        button->selected = on;
        btrcWaylandControlChanged(control);
    }
}

static int segmentedActivateAt(BtrcWaylandButton *button, double localX, double frameWidth) {
    if (!button || button->segmentCount == 0 || !(frameWidth > 0.0)) { return -1; }
    double segW = frameWidth / (double)button->segmentCount;
    int idx = (int)floor(localX / segW);
    if (idx < 0) { idx = 0; }
    if ((size_t)idx >= button->segmentCount) { idx = (int)button->segmentCount - 1; }
    if (!button->segments[idx].enabled) { return -1; }
    button->selectedSegment = idx;
    return idx;
}

static int segmentedStepKey(BtrcWaylandButton *button, int delta) {
    if (!button || button->segmentCount == 0 || delta == 0) { return -1; }
    int count = (int)button->segmentCount;
    int start = button->selectedSegment;
    int idx = start < 0 ? (delta > 0 ? 0 : count - 1) : start + delta;
    while (idx >= 0 && idx < count) {
        if (button->segments[idx].enabled) {
            button->selectedSegment = idx;
            return idx;
        }
        idx += delta;
    }
    return -1;
}

BtrcShimControl *btrcShimSegmentedCreate(unsigned int id) {
    static const BtrcWaylandButtonMethods segmentedMethods = {destroy, measure, paint, setFont, NULL, segmentedActivateAt, segmentedStepKey};
    BtrcWaylandButton *button = calloc(1, sizeof *button);
    if (!button) { return NULL; }
    button->isSegmented = true;
    button->selectedSegment = -1;
    button->fontSize = 13;
    return btrcWaylandAdoptButton(id, button, &segmentedMethods);
}

void btrcShimSegmentedClear(BtrcShimControl *control) {
    BtrcWaylandButton *button = btrcWaylandButtonState(control);
    if (!button || !button->isSegmented) { return; }
    freeSegments(button);
    btrcWaylandControlChanged(control);
}

void btrcShimSegmentedAppend(BtrcShimControl *control, const char *label, const char *symbol, bool enabled) {
    BtrcWaylandButton *button = btrcWaylandButtonState(control);
    if (!button || !button->isSegmented) { return; }
    if (button->segmentCount == button->segmentCapacity) {
        size_t nextCap = button->segmentCapacity ? button->segmentCapacity * 2u : 4u;
        if (nextCap > SIZE_MAX / sizeof(BtrcWaylandSegment)) { return; }
        BtrcWaylandSegment *next = realloc(button->segments, nextCap * sizeof *next);
        if (!next) { return; }
        button->segments = next;
        button->segmentCapacity = nextCap;
    }
    BtrcWaylandSegment *seg = &button->segments[button->segmentCount];
    memset(seg, 0, sizeof *seg);
    if (!btrcWaylandSetControlText(&seg->label, label ? label : "")) { return; }
    seg->symbol = copyString(symbol ? symbol : "");
    seg->enabled = enabled;
    button->segmentCount++;
    btrcWaylandControlChanged(control);
}

void btrcShimSegmentedSetSelected(BtrcShimControl *control, int index) {
    BtrcWaylandButton *button = btrcWaylandButtonState(control);
    if (!button || !button->isSegmented) { return; }
    int clamped = (index >= 0 && (size_t)index < button->segmentCount) ? index : -1;
    if (button->selectedSegment != clamped) {
        button->selectedSegment = clamped;
        btrcWaylandControlDamaged(control);
    }
}

void btrcShimSegmentedSetSegmentIcon(BtrcShimControl *control, int index, const char *symbol) {
    BtrcWaylandButton *button = btrcWaylandButtonState(control);
    if (!button || !button->isSegmented || index < 0 || (size_t)index >= button->segmentCount) { return; }
    char *copy = copyString(symbol ? symbol : "");
    if (!copy) { return; }
    free(button->segments[index].symbol);
    button->segments[index].symbol = copy;
    btrcWaylandControlChanged(control);
}

void btrcShimSegmentedSetSegmentEnabled(BtrcShimControl *control, int index, bool enabled) {
    BtrcWaylandButton *button = btrcWaylandButtonState(control);
    if (!button || !button->isSegmented || index < 0 || (size_t)index >= button->segmentCount) { return; }
    if (button->segments[index].enabled != enabled) {
        button->segments[index].enabled = enabled;
        btrcWaylandControlDamaged(control);
    }
}
