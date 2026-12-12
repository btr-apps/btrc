/* Count complete software frames submitted by the scene while forwarding
 * every submission to the real Wayland window. Many setters in one turn
 * present once; clearing a picture that shows nothing, as a shared frame on
 * the direct path does for every frame, presents nothing. */
#include "Platform.h"
#include <assert.h>
#include <string.h>

static unsigned presents;
bool __real_btrcWaylandWindowPaintDamage(BtrcWaylandWindow *, const uint32_t *, int, int, size_t, const BtrcWaylandDamage *);
bool __wrap_btrcWaylandWindowPaintDamage(BtrcWaylandWindow *w, const uint32_t *pixels, int width, int height, size_t stride,
                                         const BtrcWaylandDamage *damage) {
    ++presents;
    return __real_btrcWaylandWindowPaintDamage(w, pixels, width, height, stride, damage);
}

int main(void) {
    assert(btrcShimInit());
    BtrcShimWindow *w = btrcShimWindowCreate("btrc grouped state changes", 128, 80);
    BtrcShimControl *fill = btrcShimFillCreate(1);
    assert(w && fill);
    btrcShimWindowBeginPlacement(w);
    btrcShimWindowPlace(w, fill, 0, 0, 128, 80, 0, 0, 128, 80);
    btrcShimWindowEndPlacement(w);
    assert(btrcShimWindowShow(w));
    BtrcShimEvent event;
    do { assert(btrcShimWaitEvent(&event, 5000)); } while (event.type != BTRC_SHIM_EVENT_WINDOW_SHOWN);
    unsigned previous = presents;
    for (int i = 0; i < 64; i++) { btrcShimFillSet(fill, i, 0, 0, 255, 0); }
    assert(presents == previous);
    unsigned char pixels[128 * 80 * 4] = {0};
    assert(btrcShimWindowDrawControls(w, pixels, 128, 80));
    assert(!memcmp(pixels, (unsigned char[]){63,0,0,255}, 4));
    assert(presents == previous);
    unsigned long long deadline = btrcShimTicksNS() + 3000000000ULL;
    while (presents == previous && btrcShimTicksNS() < deadline) { btrcShimWaitEvent(&event, 50); }
    assert(presents == previous + 1);
    for (int i = 0; i < 5; ++i) { btrcShimWaitEvent(&event, 10); }
    assert(presents == previous + 1);

    BtrcShimControl *picture = btrcShimPictureCreate(2);
    assert(picture);
    btrcShimWindowBeginPlacement(w);
    btrcShimWindowPlace(w, fill, 0, 0, 128, 80, 0, 0, 128, 80);
    btrcShimWindowPlace(w, picture, 16, 16, 64, 40, 0, 0, 128, 80);
    btrcShimWindowEndPlacement(w);
    for (int i = 0; i < 5; ++i) { btrcShimWaitEvent(&event, 10); }
    previous = presents;
    for (int i = 0; i < 120; i++) {
        btrcWaylandPictureStorage(picture, NULL, 0, 0, 0, BTRC_WL_RGBA, NULL, NULL, NULL);
        btrcShimWaitEvent(&event, 0);
    }
    for (int i = 0; i < 5; ++i) { btrcShimWaitEvent(&event, 10); }
    assert(presents == previous && !w->sceneDirty);
    btrcShimWindowDestroy(w);
    btrcShimControlDestroy(picture);
    btrcShimControlDestroy(fill);
    return 0;
}
