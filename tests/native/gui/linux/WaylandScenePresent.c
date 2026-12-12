/* Budgets for the software scene's presents, in this thread's CPU time so a
 * busy host does not fail them: a whole window of rounded cards, and a
 * present after one card changed. A changed present repaints only that card,
 * a present with nothing changed paints nothing, and every damaged present
 * leaves exactly the frame a full repaint draws. */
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

static unsigned paints;
static int paintedLeft, paintedTop, paintedRight, paintedBottom;
bool __real_btrcWaylandWindowPaintArea(BtrcWaylandWindow *, const uint32_t *, int, int, size_t, int, int, int, int);
bool __wrap_btrcWaylandWindowPaintArea(BtrcWaylandWindow *w, const uint32_t *pixels, int width, int height, size_t stride,
                                       int left, int top, int right, int bottom) {
    ++paints;
    paintedLeft = left;
    paintedTop = top;
    paintedRight = right;
    paintedBottom = bottom;
    return __real_btrcWaylandWindowPaintArea(w, pixels, width, height, stride, left, top, right, bottom);
}

static double cpuMilliseconds(void) {
    struct timespec now;
    assert(clock_gettime(CLOCK_THREAD_CPUTIME_ID, &now) == 0);
    return (double)now.tv_sec * 1e3 + (double)now.tv_nsec / 1e6;
}

static int byTime(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return x < y ? -1 : x > y;
}

static double median(double *samples) {
    qsort(samples, SAMPLES, sizeof(*samples), byTime);
    return samples[SAMPLES / 2];
}

static BtrcShimControl *page, *sidebar, *cards[CARDS], *bar;
static double shift;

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
    btrcShimWindowPlace(w, bar, WIDTH - 16, 0, 14, HEIGHT, 0, 0, WIDTH, HEIGHT);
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

int main(void) {
    assert(btrcShimInit());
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

    /* The same placements, background and controls paint nothing. */
    unsigned before = paints;
    place(w);
    btrcShimWindowShowPicture(w, background, width, height);
    assert(btrcWaylandScenePresent(w));
    assert(paints == before);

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

    double fullMs = median(full), cardMs = median(card);
    printf("SCENE_PRESENT|%dx%d|full_ms=%.3f|card_ms=%.3f\n", width, height, fullMs, cardMs);
    if (fullMs > FULL_BUDGET_MS * scale * scale || cardMs > CARD_BUDGET_MS * scale * scale) {
        fprintf(stderr, "scene present over budget: full %.3f ms (budget %.1f), one card %.3f ms (budget %.1f)\n",
                fullMs, FULL_BUDGET_MS * scale * scale, cardMs, CARD_BUDGET_MS * scale * scale);
        return 1;
    }
    free(background);
    btrcShimWindowDestroy(w);
    for (int i = 0; i < CARDS; i++) { btrcShimControlDestroy(cards[i]); }
    btrcShimControlDestroy(page);
    btrcShimControlDestroy(sidebar);
    btrcShimControlDestroy(bar);
    return 0;
}
