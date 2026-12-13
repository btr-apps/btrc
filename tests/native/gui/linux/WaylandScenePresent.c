/* Budgets for the software scene's presents, in CPU time so a busy host does
 * not fail them: a whole window of rounded cards, and a present after one
 * card changed. A changed present repaints only that card, two changed cards
 * far apart repaint only those two, a present with nothing changed paints
 * nothing, and every damaged present leaves exactly the frame a full repaint
 * draws. Then, on the compositor's display clock (120 Hz in the headless
 * session), one card changes every frame for two seconds: no frame may be
 * dropped and a frame may cost the whole process under 1 ms of CPU. An
 * uncapped run changes and presents a card as fast as it can. Last, a list
 * of cards with labels and buttons scrolls: the frame moves, only what
 * scrolled into view is drawn, every present still matches a full repaint,
 * and a scroll frame costs under 1 ms. */
#define _POSIX_C_SOURCE 200809L
#include "Platform.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum { WIDTH = 1380, HEIGHT = 860, COLUMNS = 6, ROWS = 8, CARDS = COLUMNS * ROWS, SAMPLES = 9 };
/* A loaded 32-thread x86_64 desktop measures 9 to 13 ms and 0.1 to 0.2 ms at -O2.
 * The present this replaced took 39 ms whatever changed, and a card that
 * repaints the whole window costs about as much as the full present. */
static const double FULL_BUDGET_MS = 25.0;
static const double CARD_BUDGET_MS = 1.0;
/* Process CPU per displayed frame while one card changes every frame. */
static const double FRAME_BUDGET_MS = 1.0;
/* Process CPU for a scrolled present of the list. */
static const double SCROLL_BUDGET_MS = 1.0;
enum { ANIMATED_FRAMES = 240, UNCAPPED_FRAMES = 2000 };

static unsigned paints;
static BtrcWaylandDamage painted;
static int paintedLeft, paintedTop, paintedRight, paintedBottom;
static long long paintedArea;
bool btrcShimWindowShowColor(BtrcShimWindow *, int, int, int, int, int, int);
bool __real_btrcWaylandWindowPaintDamage(BtrcWaylandWindow *, const uint32_t *, int, int, size_t, const BtrcWaylandDamage *);
bool __wrap_btrcWaylandWindowPaintDamage(BtrcWaylandWindow *w, const uint32_t *pixels, int width, int height, size_t stride,
                                         const BtrcWaylandDamage *damage) {
    ++paints;
    painted = *damage;
    paintedArea = 0;
    paintedLeft = paintedTop = paintedRight = paintedBottom = 0;
    for (int i = 0; i < damage->count; i++) {
        BtrcWaylandPixelRect r = damage->rects[i];
        paintedArea += (long long)(r.right - r.left) * (r.bottom - r.top);
        if (!i || r.left < paintedLeft) { paintedLeft = r.left; }
        if (!i || r.top < paintedTop) { paintedTop = r.top; }
        if (!i || r.right > paintedRight) { paintedRight = r.right; }
        if (!i || r.bottom > paintedBottom) { paintedBottom = r.bottom; }
    }
    return __real_btrcWaylandWindowPaintDamage(w, pixels, width, height, stride, damage);
}

static double clockMilliseconds(clockid_t clock) {
    struct timespec now;
    assert(clock_gettime(clock, &now) == 0);
    return (double)now.tv_sec * 1e3 + (double)now.tv_nsec / 1e6;
}

static double cpuMilliseconds(void) { return clockMilliseconds(CLOCK_THREAD_CPUTIME_ID); }

static int byTime(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return x < y ? -1 : x > y;
}

static double median(double *samples) {
    qsort(samples, SAMPLES, sizeof(*samples), byTime);
    return samples[SAMPLES / 2];
}

/* Check coverage after each insertion. Once the list fills, a merge may
 * cover extra pixels, but must never drop one or paint it twice. */
static void expectDamage(const BtrcWaylandPixelRect *input, int count, int exactThrough) {
    enum { SIDE = 40 };
    bool changed[SIDE][SIDE] = {0};
    BtrcWaylandDamage damage = {0};
    for (int i = 0; i < count; i++) {
        BtrcWaylandPixelRect r = input[i];
        btrcWaylandDamageAdd(&damage, r.left, r.top, r.right, r.bottom);
        assert(damage.count >= 0 && damage.count <= BTRC_WAYLAND_DAMAGE_RECTS);
        for (int y = r.top; y < r.bottom; y++) {
            for (int x = r.left; x < r.right; x++) { changed[y][x] = true; }
        }
        bool covered[SIDE][SIDE] = {0};
        for (int k = 0; k < damage.count; k++) {
            BtrcWaylandPixelRect d = damage.rects[k];
            assert(d.left >= 0 && d.left < d.right && d.right <= SIDE);
            assert(d.top >= 0 && d.top < d.bottom && d.bottom <= SIDE);
            for (int y = d.top; y < d.bottom; y++) {
                for (int x = d.left; x < d.right; x++) {
                    assert(!covered[y][x]);
                    covered[y][x] = true;
                }
            }
        }
        for (int y = 0; y < SIDE; y++) {
            for (int x = 0; x < SIDE; x++) {
                assert(!changed[y][x] || covered[y][x]);
                if (i < exactThrough) { assert(covered[y][x] == changed[y][x]); }
            }
        }
    }
}

static void checkDamageSplits(void) {
    /* Scrollbars overlap at a corner. The pixels inside the view stay clean
     * whichever bar moves first. */
    BtrcWaylandPixelRect vertical = {34, 0, 39, 36}, horizontal = {1, 34, 36, 39};
    expectDamage((BtrcWaylandPixelRect[]){vertical, horizontal, vertical}, 3, 3);
    expectDamage((BtrcWaylandPixelRect[]){horizontal, vertical, horizontal}, 3, 3);
    /* A band crosses several disjoint rectangles. */
    expectDamage((BtrcWaylandPixelRect[]){{3, 1, 6, 38}, {11, 2, 14, 39}, {23, 1, 26, 39},
                                          {1, 5, 36, 8}, {1, 15, 36, 18}}, 5, 5);
    BtrcWaylandPixelRect strips[32];
    for (int i = 0; i < 16; i++) {
        strips[i] = (BtrcWaylandPixelRect){2 * i + 1, 0, 2 * i + 2, 39};
        strips[i + 16] = (BtrcWaylandPixelRect){0, 2 * i + 1, 39, 2 * i + 2};
    }
    expectDamage(strips, 32, 16);
    /* Two bands plus the new rectangle exactly fill the list. The same
     * split one slot later needs a merge. */
    strips[14] = (BtrcWaylandPixelRect){0, 1, 3, 2};
    strips[15] = (BtrcWaylandPixelRect){2, 3, 5, 4};
    expectDamage(strips, 16, 15);
    strips[14] = (BtrcWaylandPixelRect){29, 0, 30, 39};
    expectDamage(strips, 16, 15);
}

static BtrcShimControl *page, *sidebar, *cards[CARDS], *bar, *labels[CARDS], *buttons[CARDS];
static double shift;
static int barInset;

static void cardFrame(int index, double *x, double *y) {
    *x = 220 + (index % COLUMNS) * 190 + (index == 0 ? shift : 0);
    *y = 20 + (index / COLUMNS) * 104;
}

static void place(BtrcShimWindow *w) {
    btrcShimWindowBeginPlacement(w);
    btrcShimWindowPlace(w, page, 0, 0, WIDTH, HEIGHT, 0, 0, WIDTH, HEIGHT);
    btrcShimWindowPlace(w, sidebar, 8, 8, 196, HEIGHT - 16, 0, 0, WIDTH, HEIGHT);
    for (int i = 0; i < CARDS; i++) {
        double x, y;
        cardFrame(i, &x, &y);
        btrcShimWindowPlace(w, cards[i], x, y, 176, 92, 210, 0, WIDTH - 230, HEIGHT);
    }
    btrcShimWindowPlace(w, bar, WIDTH - 16 - barInset, 0, 14, HEIGHT, 0, 0, WIDTH, HEIGHT);
    btrcShimWindowEndPlacement(w);
}

static double listWidth = WIDTH, listHeight = HEIGHT;

/* The cards in one column, scrolled by `offset` inside a viewport, each with a
 * label and a button; the sidebar before them and the scroll bar after. */
static void placeList(BtrcShimWindow *w, double offset) {
    btrcShimWindowBeginPlacement(w);
    btrcShimWindowPlace(w, page, 0, 0, listWidth, listHeight, 0, 0, listWidth, listHeight);
    btrcShimWindowPlace(w, sidebar, 8, 8, 196, listHeight - 16, 0, 0, listWidth, listHeight);
    for (int i = 0; i < CARDS; i++) {
        double y = 16 + i * 72 - offset;
        if (y + 64 < 0 || y > listHeight) { continue; }
        btrcShimWindowPlace(w, cards[i], 236, y, listWidth - 280, 64, 220, 0, listWidth - 236, listHeight);
        /* The label is clipped to its card, as a card clips its contents. */
        double top = y > 0 ? y : 0, bottom = y + 64 < listHeight ? y + 64 : listHeight;
        btrcShimWindowPlace(w, labels[i], 252, y + 20, 300, 24, 236, top, listWidth - 280, bottom - top);
        btrcShimWindowPlace(w, buttons[i], listWidth - 160, y + 14, 96, 36, 220, 0, listWidth - 236, listHeight);
    }
    btrcShimWindowPlace(w, bar, listWidth - 16, 0, 14, listHeight, 0, 0, listWidth, listHeight);
    btrcShimWindowEndPlacement(w);
}

/* The frame a full repaint of the window draws, premultiplied. */
static void expectFullRepaint(BtrcShimWindow *w) {
    int width = btrcWaylandWindowPixelWidth(w->native), height = btrcWaylandWindowPixelHeight(w->native);
    size_t count = (size_t)width * height;
    unsigned char *rgba = calloc(count, 4);
    assert(rgba && w->frame && w->frameWidth == width && w->frameHeight == height);
    if (w->background && w->backgroundWidth == width && w->backgroundHeight == height) { memcpy(rgba, w->background, count * 4); }
    assert(btrcShimWindowDrawControls(w, rgba, width, height));
    for (size_t i = 0; i < count; i++) {
        unsigned r = rgba[i*4], g = rgba[i*4+1], b = rgba[i*4+2], a = rgba[i*4+3];
        uint32_t want = a << 24 | ((r*a+127)/255) << 16 | ((g*a+127)/255) << 8 | ((b*a+127)/255);
        if (w->frame[i] != want) {
            fprintf(stderr, "pixel %zu,%zu is %08x, a full repaint draws %08x\n", i % width, i / width, (unsigned)w->frame[i], (unsigned)want);
            abort();
        }
    }
    free(rgba);
}

/* Distinct pixels catch a row overwritten before the new stride can read it.
 * Keep the window hidden so no compositor configure can change the sizes. */
static void checkCanvasResize(void) {
    BtrcShimWindow *w = btrcShimWindowCreate("canvas resize", 40, 32);
    assert(w);
    const int sizes[][2] = {{40, 32}, {34, 31}, {42, 32}, {42, 28}, {42, 33}, {80, 60}, {20, 20}};
    uint32_t *canvas = NULL;
    unsigned serial = 0;
    int oldWidth = 0, oldHeight = 0;
    for (size_t i = 0; i < sizeof sizes / sizeof sizes[0]; i++) {
        int width = sizes[i][0], height = sizes[i][1];
        if (i == 2) { btrcShimWindowSetSize(w, 33, 30); }
        btrcShimWindowSetSize(w, width, height);
        unsigned previous = serial;
        uint32_t *next = btrcWaylandWindowCanvas(w->native, width, height, &serial);
        assert(next && previous != serial);
        if (i && i < 5) { assert(next == canvas); }
        canvas = next;
        if (i) {
            int keepW, keepH;
            assert(btrcWaylandWindowCanvasKept(w->native, serial, previous, &keepW, &keepH));
            assert(keepW == (width < oldWidth ? width : oldWidth));
            assert(keepH == (height < oldHeight ? height : oldHeight));
            for (int y = 0; y < keepH; y++) {
                for (int x = 0; x < keepW; x++) { assert(canvas[y * width + x] == (uint32_t)(y * oldWidth + x)); }
            }
        }
        for (int p = 0; p < width * height; p++) { canvas[p] = (uint32_t)p; }
        oldWidth = width;
        oldHeight = height;
    }
    btrcShimWindowDestroy(w);
}

static void checkSolidBackground(void) {
    BtrcShimWindow *w = btrcShimWindowCreate("background", 12, 8);
    assert(w);
    assert(!btrcShimWindowShowColor(w, 0, 8, 9, 73, 195, 128));
    assert(!btrcShimWindowShowColor(w, 12, 8, -1, 73, 195, 128));
    assert(!btrcShimWindowShowColor(w, 12, 8, 9, 73, 195, 256));
    assert(btrcShimWindowShowColor(w, 12, 8, 9, 73, 195, 128));
    assert(w->backgroundUniform);
    expectFullRepaint(w);
    unsigned before = paints;
    assert(btrcShimWindowShowColor(w, 12, 8, 9, 73, 195, 128));
    assert(paints == before);
    unsigned char rgba[12 * 8 * 4];
    for (size_t i = 0; i < sizeof rgba; i += 4) { memcpy(rgba + i, (unsigned char[]){9, 73, 195, 128}, 4); }
    assert(!memcmp(w->background, rgba, sizeof rgba));
    rgba[sizeof rgba - 1] = 127;
    btrcShimWindowShowPicture(w, rgba, 12, 8);
    assert(!w->backgroundUniform && !memcmp(w->background, rgba, sizeof rgba));
    expectFullRepaint(w);
    assert(btrcShimWindowShowColor(w, 12, 8, 9, 73, 195, 128));
    assert(w->backgroundUniform && w->background[sizeof rgba - 1] == 128);
    expectFullRepaint(w);
    btrcShimWindowShowPicture(w, NULL, 0, 0);
    assert(!w->background);
    expectFullRepaint(w);
    btrcShimWindowDestroy(w);
}

static void releasePlane(void *owner) { ++*(unsigned *)owner; }

static void checkAlignedPlane(void) {
    enum { W = 8, H = 6, STRIDE = 4 * W + 3 };
    BtrcShimWindow *w = btrcShimWindowCreate("aligned plane", W, H);
    BtrcShimControl *picture = btrcShimPictureCreate(8);
    assert(w && picture && btrcShimWindowShowColor(w, W, H, 0, 0, 0, 255));
    btrcShimWindowBeginPlacement(w);
    btrcShimWindowPlace(w, picture, -2, 0, W, H, 1, 0, 5, H);
    btrcShimWindowEndPlacement(w);
    unsigned released = 0;
    unsigned char bytes[1 + 2 * STRIDE] = {0};
    unsigned char *plane = bytes + 1;
    memcpy(plane + 12, (unsigned char[]){33, 17, 128, 128, 7, 21, 61, 0, 11, 19, 23, 255, 0, 0, 255, 64}, 16);
    memcpy(plane + STRIDE + 12, (unsigned char[]){1, 2, 3, 123}, 4);
    btrcWaylandPictureStorage(picture, plane, STRIDE, W, 2, BTRC_WL_DRM_XRGB, &released, releasePlane, NULL);
    assert(btrcWaylandScenePresent(w) && !released);
    assert(w->frame[2 * W] == 0xff000000u && w->frame[2 * W + 2] == 0xff3d1507u && w->frame[3 * W + 1] == 0xff030201u);
    BtrcWaylandDamage damage = {.count = 1, .rects = {{0, 0, 1, 1}}};
    btrcWaylandPictureStorage(picture, plane, STRIDE, W, 2, BTRC_WL_DRM_ARGB, &released, releasePlane, &damage);
    assert(btrcWaylandScenePresent(w) && released == 1);
    assert(w->frame[2 * W + 1] == 0xff801121u && w->frame[2 * W + 2] == 0xff000000u);
    assert(w->frame[2 * W + 3] == 0xff17130bu && w->frame[2 * W + 4] == 0xff400000u);
    btrcWaylandPictureStorage(picture, plane, STRIDE, W, 2, BTRC_WL_RGBA, &released, releasePlane, NULL);
    assert(btrcWaylandScenePresent(w) && released == 2);
    assert(w->frame[2 * W + 1] == 0xff110940u && w->frame[2 * W + 3] == 0xff0b1317u);
    btrcShimWindowDestroy(w);
    btrcShimControlDestroy(picture);
    assert(released == 3);
}

/* A padded plane fitted into a letterboxed, clipped view. Two deliveries
 * before a present must repaint both source changes, including the pixels
 * that interpolate them, without touching the rest of the view. */
static void checkPictureDamage(void) {
    enum { W = 80, H = 56, PW = 32, PH = 8, STRIDE = 4 * PW + 5 };
    BtrcShimWindow *w = btrcShimWindowCreate("picture damage", W, H);
    BtrcShimControl *picture = btrcShimPictureCreate(7);
    assert(w && picture && btrcShimWindowShowColor(w, W, H, 0, 0, 0, 255));
    btrcShimWindowBeginPlacement(w);
    btrcShimWindowPlace(w, picture, 8, 4, 64, 48, 10, 0, 56, H);
    btrcShimWindowEndPlacement(w);
    unsigned released = 0;
    unsigned char planes[4][1 + STRIDE * PH];
    memset(planes, 0, sizeof planes);
    for (int y = 0; y < PH; ++y) {
        for (int x = 0; x < PW; ++x) {
            memcpy(planes[0] + 1 + y * STRIDE + x * 4, (unsigned char[]){19, 37, 89, 0}, 4);
        }
    }
    BtrcWaylandDamage damage = {.count = 1, .rects = {{4, 1, 5, 2}}};
    btrcWaylandPictureStorage(picture, planes[0] + 1, STRIDE, PW, PH, BTRC_WL_DRM_XRGB, &released, releasePlane, &damage);
    assert(btrcWaylandScenePresent(w) && !released);
    assert(paintedTop == 19 && paintedBottom == 37 && paintedArea <= 58 * 18);
    assert(w->frame[20 * W + 12] == 0xff592513u && w->frame[19 * W + 12] == 0xff000000u);
    expectFullRepaint(w);
    memcpy(planes[1], planes[0], sizeof planes[0]);
    planes[1][1 + STRIDE + 4 * 4 + 2] = 255;
    btrcWaylandPictureStorage(picture, planes[1] + 1, STRIDE, PW, PH, BTRC_WL_DRM_XRGB, &released, releasePlane, &damage);
    memcpy(planes[2], planes[1], sizeof planes[0]);
    planes[2][1 + 6 * STRIDE + 22 * 4] = 255;
    damage.rects[0] = (BtrcWaylandPixelRect){22, 6, 23, 7};
    btrcWaylandPictureStorage(picture, planes[2] + 1, STRIDE, PW, PH, BTRC_WL_DRM_XRGB, &released, releasePlane, &damage);
    assert(btrcWaylandScenePresent(w) && released == 2);
    assert(painted.count == 2 && paintedArea <= 2 * 6 * 6);
    assert(w->frame[21 * W + 15] != 0xff592513u && w->frame[31 * W + 51] != 0xff592513u);
    expectFullRepaint(w);
    unsigned before = paints;
    memcpy(planes[3], planes[2], sizeof planes[0]);
    planes[3][1 + 31 * 4] = 0;
    damage.rects[0] = (BtrcWaylandPixelRect){31, 0, 32, 1};
    btrcWaylandPictureStorage(picture, planes[3] + 1, STRIDE, PW, PH, BTRC_WL_DRM_XRGB, &released, releasePlane, &damage);
    assert(btrcWaylandScenePresent(w) && paints == before && released == 3);
    expectFullRepaint(w);
    /* A change in aspect must also clear the old picture. */
    damage.rects[0] = (BtrcWaylandPixelRect){0, 0, 1, 1};
    btrcWaylandPictureStorage(picture, planes[0] + 1, STRIDE, 4, PH, BTRC_WL_DRM_XRGB, &released, releasePlane, &damage);
    assert(btrcWaylandScenePresent(w) && released == 4);
    assert(w->frame[20 * W + 12] == 0xff000000u && w->frame[4 * W + 40] == 0xff592513u);
    expectFullRepaint(w);
    btrcShimPictureSet(picture, NULL, 0, 0);
    assert(btrcWaylandScenePresent(w) && released == 5);
    expectFullRepaint(w);
    before = paints;
    btrcShimPictureSet(picture, NULL, 0, 0);
    btrcShimWindowBeginPlacement(w);
    btrcShimWindowPlace(w, picture, 0, 4, 64, 48, 0, 0, W, H);
    btrcShimWindowEndPlacement(w);
    assert(paints == before && !w->sceneDirty);
    btrcShimWindowDestroy(w);
    btrcShimControlDestroy(picture);
}

int main(void) {
    checkDamageSplits();
    assert(btrcShimInit());
    checkCanvasResize();
    checkSolidBackground();
    checkAlignedPlane();
    checkPictureDamage();
    BtrcShimWindow *w = btrcShimWindowCreate("btrc scene present budget", WIDTH, HEIGHT);
    assert(w);
    page = btrcShimFillCreate(1);
    sidebar = btrcShimFillCreate(2);
    bar = btrcShimScrollbarCreate(3, true);
    assert(page && sidebar && bar);
    btrcShimFillSet(page, 30, 30, 33, 255, 0);
    btrcShimFillSet(sidebar, 44, 44, 48, 255, 12);
    btrcShimFillSetBorder(sidebar, 255, 255, 255, 40, 1);
    btrcShimScrollbarSet(bar, 120, HEIGHT, 3 * HEIGHT);
    for (int i = 0; i < CARDS; i++) {
        cards[i] = btrcShimFillCreate((unsigned)(10 + i));
        assert(cards[i]);
        btrcShimFillSet(cards[i], 58, 58, 64, 230, 12);
        btrcShimFillSetBorder(cards[i], 255, 255, 255, 30, 1);
    }
    place(w);
    assert(btrcShimWindowShow(w));
    BtrcShimEvent event;
    do { assert(btrcShimWaitEvent(&event, 5000)); } while (event.type != BTRC_SHIM_EVENT_WINDOW_SHOWN);
    int width = btrcWaylandWindowPixelWidth(w->native), height = btrcWaylandWindowPixelHeight(w->native);
    double scale = btrcWaylandWindowPixelDensity(w->native);
    unsigned char *background = malloc((size_t)width * height * 4);
    assert(background);
    for (size_t i = 0; i < (size_t)width * height; i++) { memcpy(background + i * 4, (unsigned char[]){30, 30, 33, 255}, 4); }
    btrcShimWindowShowPicture(w, background, width, height);
    expectFullRepaint(w);

    double full[SAMPLES], card[SAMPLES];
    for (int i = 0; i < SAMPLES; i++) {
        btrcWaylandSceneDamageAll(w);
        double start = cpuMilliseconds();
        assert(btrcWaylandScenePresent(w));
        full[i] = cpuMilliseconds() - start;
        assert(paintedLeft == 0 && paintedTop == 0 && paintedRight == width && paintedBottom == height);
    }
    expectFullRepaint(w);

    for (int i = 0; i < SAMPLES; i++) {
        BtrcShimControl *changed = cards[7 + i];
        btrcShimFillSet(changed, 90 + i, 120, 200, 255, 12);
        unsigned before = paints;
        double start = cpuMilliseconds();
        assert(btrcWaylandScenePresent(w));
        card[i] = cpuMilliseconds() - start;
        double x, y;
        cardFrame(7 + i, &x, &y);
        assert(paints == before + 1);
        assert(paintedLeft >= (int)(x * scale) - 2 && paintedRight <= (int)((x + 176) * scale) + 2);
        assert(paintedTop >= (int)(y * scale) - 2 && paintedBottom <= (int)((y + 92) * scale) + 2);
    }
    expectFullRepaint(w);

    /* Two cards at opposite corners repaint two card-sized areas, not the
     * window between them. */
    double pair[SAMPLES];
    for (int i = 0; i < SAMPLES; i++) {
        btrcShimFillSet(cards[1], 70 + i, 90, 160, 255, 12);
        btrcShimFillSet(cards[CARDS - 2], 70 + i, 160, 90, 255, 12);
        unsigned previous = paints;
        double start = cpuMilliseconds();
        assert(btrcWaylandScenePresent(w));
        pair[i] = cpuMilliseconds() - start;
        assert(paints == previous + 1 && painted.count == 2);
        assert(paintedArea <= 2 * (long long)((176 + 4) * scale + 2) * (long long)((92 + 4) * scale + 2));
    }
    expectFullRepaint(w);

    /* The same placements, background and controls paint nothing. */
    unsigned before = paints;
    place(w);
    btrcShimWindowShowPicture(w, background, width, height);
    assert(btrcWaylandScenePresent(w));
    assert(paints == before);

    /* A single moving bar matches the old one but cannot scroll the view.
     * Its match must not suppress damage at the old position. */
    barInset = 20;
    place(w);
    expectFullRepaint(w);
    barInset = 0;
    place(w);
    expectFullRepaint(w);
    before = paints;

    /* A moved card damages where it was and where it is; a changed band of
     * the background damages those rows. */
    shift = 37.5;
    place(w);
    assert(paints == before + 1);
    expectFullRepaint(w);
    for (int y = 300; y < 340 && y < height; y++) { memset(background + (size_t)y * width * 4, 90, (size_t)width * 4); }
    btrcShimWindowShowPicture(w, background, width, height);
    assert(paints == before + 2 && paintedTop == (height > 300 ? 300 : 0));
    expectFullRepaint(w);

    double fullMs = median(full), cardMs = median(card), pairMs = median(pair);
    printf("SCENE_PRESENT|%dx%d|full_ms=%.3f|card_ms=%.3f|two_cards_ms=%.3f\n", width, height, fullMs, cardMs, pairMs);
    if (fullMs > FULL_BUDGET_MS * scale * scale || cardMs > CARD_BUDGET_MS * scale * scale ||
        pairMs > 2 * CARD_BUDGET_MS * scale * scale) {
        fprintf(stderr, "scene present over budget: full %.3f ms (budget %.1f), one card %.3f ms, two cards %.3f ms (budget %.1f a card)\n",
                fullMs, FULL_BUDGET_MS * scale * scale, cardMs, pairMs, CARD_BUDGET_MS * scale * scale);
        return 1;
    }

    /* On the display clock: change a card each frame and present it, as an
     * application's render does. Each display frame's change must reach the
     * screen in a frame of its own: a display frame without a presented
     * frame of the window is a dropped frame. The compositor's own timing is
     * reported too: a presented frame more than one and a half refresh
     * periods after the one before it means the compositor skipped a frame. */
    btrcShimWindowSetDisplayFrameActive(w, true);
    int refresh = 0, displayFrames = 0, late = 0;
    unsigned frames = btrcWaylandWindowFrames(w->native), firstFrames = 0;
    uint32_t lastPresented = 0;
    double cpuStart = 0, wallStart = 0;
    while (displayFrames < ANIMATED_FRAMES) {
        assert(btrcShimWaitEvent(&event, 1000));
        if (btrcWaylandWindowFrames(w->native) != frames) {
            uint32_t presented = btrcWaylandWindowPresentedMs(w->native);
            if (displayFrames > 1 && refresh > 0) {
                double period = 1e6 / refresh, gap = (double)(uint32_t)(presented - lastPresented);
                if (gap > 1.5 * period) { late += (int)(gap / period + 0.5) - 1; }
            }
            frames = btrcWaylandWindowFrames(w->native);
            lastPresented = presented;
        }
        if (event.type != BTRC_SHIM_EVENT_DISPLAY_FRAME) { continue; }
        if (!displayFrames) {
            firstFrames = btrcWaylandWindowFrames(w->native);
            cpuStart = clockMilliseconds(CLOCK_PROCESS_CPUTIME_ID);
            wallStart = clockMilliseconds(CLOCK_MONOTONIC);
        }
        refresh = event.frameRefreshRateMillihertz;
        ++displayFrames;
        btrcShimFillSet(cards[displayFrames % CARDS], (unsigned char)(displayFrames * 7), 90, 160, 255, 12);
        assert(btrcWaylandScenePresent(w));
    }
    double frameMs = (clockMilliseconds(CLOCK_PROCESS_CPUTIME_ID) - cpuStart) / ANIMATED_FRAMES;
    double seconds = (clockMilliseconds(CLOCK_MONOTONIC) - wallStart) / 1e3;
    btrcShimWindowSetDisplayFrameActive(w, false);
    /* The last change is presented at the next display frame. */
    double settle = clockMilliseconds(CLOCK_MONOTONIC) + 200;
    while (btrcWaylandWindowFrames(w->native) - firstFrames < (unsigned)ANIMATED_FRAMES && clockMilliseconds(CLOCK_MONOTONIC) < settle) {
        btrcShimWaitEvent(&event, 10);
    }
    int dropped = ANIMATED_FRAMES - (int)(btrcWaylandWindowFrames(w->native) - firstFrames);
    printf("SCENE_DISPLAY|refresh_mhz=%d|frames=%d|seconds=%.3f|dropped=%d|compositor_late=%d|cpu_ms_per_frame=%.3f\n",
           refresh, ANIMATED_FRAMES, seconds, dropped, late, frameMs);
    expectFullRepaint(w);

    /* Uncapped: change and present back to back, taking whatever events
     * are ready without waiting for the display. */
    frames = btrcWaylandWindowFrames(w->native);
    cpuStart = clockMilliseconds(CLOCK_PROCESS_CPUTIME_ID);
    wallStart = clockMilliseconds(CLOCK_MONOTONIC);
    for (int i = 0; i < UNCAPPED_FRAMES; i++) {
        btrcShimFillSet(cards[i % CARDS], (unsigned char)i, 160, 90, 255, 12);
        assert(btrcWaylandScenePresent(w));
        while (btrcShimWaitEvent(&event, 0)) {}
    }
    double uncappedMs = (clockMilliseconds(CLOCK_PROCESS_CPUTIME_ID) - cpuStart) / UNCAPPED_FRAMES;
    double uncappedSeconds = (clockMilliseconds(CLOCK_MONOTONIC) - wallStart) / 1e3;
    printf("SCENE_UNCAPPED|presents=%d|presents_per_s=%.0f|committed=%u|cpu_ms_per_present=%.3f\n", UNCAPPED_FRAMES,
           UNCAPPED_FRAMES / uncappedSeconds, btrcWaylandWindowFrames(w->native) - frames, uncappedMs);
    expectFullRepaint(w);
    if (refresh < 119000 || dropped > 0 || frameMs > FRAME_BUDGET_MS * scale * scale || uncappedMs > FRAME_BUDGET_MS * scale * scale) {
        fprintf(stderr, "display run missed: %d mHz (want 120 Hz or faster), %d dropped, %.3f ms a frame, %.3f ms a present uncapped (budget %.1f)\n",
                refresh, dropped, frameMs, uncappedMs, FRAME_BUDGET_MS * scale * scale);
        return 1;
    }

    /* Scrolling a list over the one-colour background. Whole-pixel offsets
     * move the frame; a fractional one repaints what moved. Either way the
     * frame is a full repaint's. */
    for (size_t i = 0; i < (size_t)width * height; i++) { memcpy(background + i * 4, (unsigned char[]){30, 30, 33, 255}, 4); }
    btrcShimWindowShowPicture(w, background, width, height);
    for (int i = 0; i < CARDS; i++) {
        char text[32];
        snprintf(text, sizeof text, "Virtual machine %d", i + 1);
        labels[i] = btrcShimLabelCreate((unsigned)(100 + i), text);
        buttons[i] = btrcShimButtonCreate((unsigned)(200 + i), "Open");
        assert(labels[i] && buttons[i]);
        btrcShimFillSet(cards[i], 58, 58, 64, 230, 10);
    }
    double offset = 0;
    placeList(w, offset);
    assert(btrcWaylandScenePresent(w));
    expectFullRepaint(w);
    const double steps[] = {7, 7, 13, -5, 0.5, 9.5, 48, -120, 3};
    double scroll[SAMPLES];
    for (int i = 0; i < SAMPLES; i++) {
        offset += steps[i];
        double start = cpuMilliseconds();
        placeList(w, offset);
        btrcShimScrollbarSet(bar, offset, HEIGHT, CARDS * 72);
        assert(btrcWaylandScenePresent(w));
        scroll[i] = cpuMilliseconds() - start;
        expectFullRepaint(w);
    }
    /* Scrolled twice before a present, with a card changed between. */
    placeList(w, offset += 11);
    btrcShimFillSet(cards[20], 120, 60, 60, 255, 10);
    placeList(w, offset += 6);
    assert(btrcWaylandScenePresent(w));
    expectFullRepaint(w);
    /* Resized at the same scale: the old frame is kept where it overlaps,
     * and the result is still a full repaint's. */
    const int sizes[][2] = {{WIDTH - 80, HEIGHT - 60}, {WIDTH, HEIGHT}, {WIDTH, HEIGHT - 60}, {WIDTH, HEIGHT}};
    for (size_t i = 0; i < sizeof sizes / sizeof sizes[0]; i++) {
        btrcShimWindowSetSize(w, sizes[i][0], sizes[i][1]);
        for (int turn = 0; turn < 20; turn++) { btrcShimWaitEvent(&event, 5); }
        listWidth = sizes[i][0];
        listHeight = sizes[i][1];
        int pixelWidth = btrcWaylandWindowPixelWidth(w->native), pixelHeight = btrcWaylandWindowPixelHeight(w->native);
        assert(pixelWidth <= width && pixelHeight <= height);
        if (i < 2) { btrcShimWindowShowPicture(w, background, pixelWidth, pixelHeight); }
        else { assert(btrcShimWindowShowColor(w, pixelWidth, pixelHeight, 30, 30, 33, 255)); }
        assert(w->backgroundUniform && !memcmp(w->background, background, (size_t)pixelWidth * pixelHeight * 4));
        placeList(w, offset);
        assert(btrcWaylandScenePresent(w));
        expectFullRepaint(w);
    }
    double scrollMs = median(scroll);
    printf("SCENE_SCROLL|cpu_ms_per_frame=%.3f\n", scrollMs);
    if (scrollMs > SCROLL_BUDGET_MS * scale * scale) {
        fprintf(stderr, "scrolled present over budget: %.3f ms (budget %.1f)\n", scrollMs, SCROLL_BUDGET_MS * scale * scale);
        return 1;
    }
    free(background);
    btrcShimWindowDestroy(w);
    for (int i = 0; i < CARDS; i++) {
        btrcShimControlDestroy(cards[i]);
        btrcShimControlDestroy(labels[i]);
        btrcShimControlDestroy(buttons[i]);
    }
    btrcShimControlDestroy(page);
    btrcShimControlDestroy(sidebar);
    btrcShimControlDestroy(bar);
    return 0;
}
