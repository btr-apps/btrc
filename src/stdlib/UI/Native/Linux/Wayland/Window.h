/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef BTRC_WAYLAND_WINDOW_H
#define BTRC_WAYLAND_WINDOW_H

#include "Wire.h"
#include "../../Shim/Shim.h"

typedef struct BtrcWaylandDisplay BtrcWaylandDisplay;
typedef struct BtrcWaylandWindow BtrcWaylandWindow;
typedef struct BtrcWaylandGPUView BtrcWaylandGPUView;
typedef struct BtrcWaylandExport BtrcWaylandExport;

/* Software windows on the compositor socket. Sizes and input are logical
 * coordinates. Each presented pixel is native-endian premultiplied ARGB. */
BtrcWaylandDisplay *btrcWaylandDisplayOpen(void);
void btrcWaylandDisplayClose(BtrcWaylandDisplay *display);
const char *btrcWaylandDisplayError(BtrcWaylandDisplay *display);
int btrcWaylandDisplayPoll(BtrcWaylandDisplay *display, int timeoutMs);
bool btrcWaylandDisplayWake(BtrcWaylandDisplay *display);
bool btrcWaylandDisplayPop(BtrcWaylandDisplay *display, BtrcShimEvent *event);
BtrcWaylandWindow *btrcWaylandWindowCreate(BtrcWaylandDisplay *display, const char *title, int width, int height);
void btrcWaylandWindowDestroy(BtrcWaylandWindow *window);
uint32_t btrcWaylandWindowId(const BtrcWaylandWindow *window);
bool btrcWaylandWindowShow(BtrcWaylandWindow *window);
/* Asks the compositor to focus the first shown window through
 * xdg_activation_v1, with the serial of the person's last input to it when
 * there is one. False without the protocol or a shown window; a compositor
 * may answer by marking the window as wanting attention instead. */
bool btrcWaylandActivate(BtrcWaylandDisplay *display);
bool btrcWaylandWindowHide(BtrcWaylandWindow *window);
bool btrcWaylandWindowMakeDialog(BtrcWaylandWindow *window, BtrcWaylandWindow *parent);
/* Which protocol blurs what is behind a window here: 2 for
 * ext_background_effect_manager_v1 offering blur, 1 for
 * org_kde_kwin_blur_manager, 0 when the compositor offers neither. */
int btrcWaylandDisplayBlur(const BtrcWaylandDisplay *display);
/* Asks the compositor to blur what is behind the window in `count`
 * rectangles of its content, each four numbers (x, y, width, height) in
 * logical points; none removes the blur. A region the compositor already
 * has is not sent again. The window's next commit applies it. False when a
 * blur is asked for and the compositor offers none, or a request fails. */
bool btrcWaylandWindowSetBlur(BtrcWaylandWindow *window, const int *rectangles, size_t count);
bool btrcWaylandWindowTitle(BtrcWaylandWindow *window, const char *title);
bool btrcWaylandWindowResize(BtrcWaylandWindow *window, int width, int height);
bool btrcWaylandWindowMinimum(BtrcWaylandWindow *window, int width, int height);
int btrcWaylandWindowWidth(const BtrcWaylandWindow *window);
int btrcWaylandWindowHeight(const BtrcWaylandWindow *window);
int btrcWaylandWindowScale(const BtrcWaylandWindow *window);
double btrcWaylandWindowPixelDensity(const BtrcWaylandWindow *window);
int btrcWaylandWindowPixelWidth(const BtrcWaylandWindow *window);
int btrcWaylandWindowPixelHeight(const BtrcWaylandWindow *window);
void btrcWaylandWindowSetDisplayFrameActive(BtrcWaylandWindow *window, bool active);
void btrcWaylandWindowBeginBatch(BtrcWaylandWindow *window);
void btrcWaylandWindowEndBatch(BtrcWaylandWindow *window);
void btrcWaylandWindowTextInput(BtrcWaylandWindow *window, bool active);
bool btrcWaylandWindowMapped(const BtrcWaylandWindow *window);
void btrcWaylandWindowDidMap(BtrcWaylandWindow *window);
bool btrcWaylandWindowPaint(BtrcWaylandWindow *window, const uint32_t *pixels, int width, int height, size_t strideBytes);
/* `pixels` is a whole frame of which only the area [left, right) x [top,
 * bottom) changed since the last paint; the window copies just that area. */
bool btrcWaylandWindowPaintArea(BtrcWaylandWindow *window, const uint32_t *pixels, int width, int height, size_t strideBytes,
                                int left, int top, int right, int bottom);
/* Up to BTRC_WAYLAND_DAMAGE_RECTS disjoint pixel rectangles, [left, right)
 * x [top, bottom). Adding a rectangle merges it with one it overlaps or
 * touches when the two make a rectangle, and otherwise cuts it to fit;
 * past the limit it joins the one it grows least, so the area stays close
 * to what changed even when changes are far apart. */
enum { BTRC_WAYLAND_DAMAGE_RECTS = 16 };
typedef struct { int left, top, right, bottom; } BtrcWaylandPixelRect;
typedef struct {
    BtrcWaylandPixelRect rects[BTRC_WAYLAND_DAMAGE_RECTS];
    int count;
} BtrcWaylandDamage;
void btrcWaylandDamageAdd(BtrcWaylandDamage *damage, int left, int top, int right, int bottom);
/* As btrcWaylandWindowPaintArea, for each rectangle of `damage`. */
bool btrcWaylandWindowPaintDamage(BtrcWaylandWindow *window, const uint32_t *pixels, int width, int height, size_t strideBytes,
                                  const BtrcWaylandDamage *damage);
unsigned btrcWaylandWindowFrames(const BtrcWaylandWindow *window);
/* The compositor's millisecond clock when it last presented a frame of the window. */
uint32_t btrcWaylandWindowPresentedMs(const BtrcWaylandWindow *window);
/* The window's own frame pixels, width by height, for a painter to draw in
 * place: btrcWaylandWindowPaintDamage then copies nothing. `serial` changes
 * when the pixels are new and hold no frame. NULL for another size. */
uint32_t *btrcWaylandWindowCanvas(BtrcWaylandWindow *window, int width, int height, unsigned *serial);
/* After a resize at the same scale, new pixels start as a copy of the old
 * ones where both sizes overlap. True when the pixels numbered `serial` were
 * made so from the pixels numbered `from`, with the overlap's size. */
bool btrcWaylandWindowCanvasKept(const BtrcWaylandWindow *window, unsigned serial, unsigned from, int *width, int *height);

/* Display an input-transparent, compositor-positioned tooltip anchored to
 * the parent. Pixels are premultiplied ARGB at the parent's current scale. */
bool btrcWaylandWindowPopup(BtrcWaylandWindow *window, int x, int y, int width, int height, const uint32_t *pixels);
/* An interactive xdg-popup uses the seat serial from the real opening
 * press. Pointer events use popup-local points. An outside click notifies
 * dismissed once; a client closing its own popup receives no notification. */
typedef struct {
    bool (*input)(void *owner, const BtrcShimEvent *event);
    bool (*dismissed)(void *owner);
} BtrcWaylandMenuEvents;
bool btrcWaylandWindowMenu(BtrcWaylandWindow *window, int x, int y, int anchorWidth, int anchorHeight,
                           int width, int height, const uint32_t *pixels, size_t pixelCount, const BtrcWaylandMenuEvents *events,
                           void *owner);
bool btrcWaylandWindowSubmenu(BtrcWaylandWindow *window, int x, int y, int anchorWidth, int anchorHeight,
                              int width, int height, const uint32_t *pixels, size_t count,
                              const BtrcWaylandMenuEvents *events, void *owner);
void btrcWaylandWindowCloseMenuLevel(BtrcWaylandWindow *window);
typedef bool (*BtrcWaylandBarPainter)(BtrcWaylandWindow *, uint32_t *, int width, int height, int scale);
bool btrcWaylandWindowMenuBar(BtrcWaylandWindow *window, int height, BtrcWaylandBarPainter paint);
bool btrcWaylandWindowUpdateMenu(BtrcWaylandWindow *window, const uint32_t *pixels, size_t pixelCount);
void btrcWaylandWindowClosePopup(BtrcWaylandWindow *window);

/* A portal holds this export while its native dialog is parented to the
 * toplevel. Poll the display for the identifier; releasing the export or
 * destroying the window revokes the foreign application's parent handle. */
BtrcWaylandExport *btrcWaylandWindowExport(BtrcWaylandWindow *window);
const char *btrcWaylandExportIdentifier(const BtrcWaylandExport *token);
void btrcWaylandExportRelease(BtrcWaylandExport *token);

/* A driver-owned swap chain presents on this input-transparent child of the
 * existing software window. Release driver resources before destroying it. */
BtrcWaylandGPUView *btrcWaylandWindowAttachGPU(BtrcWaylandWindow *window, int x, int y);
void *btrcWaylandGPUViewDisplay(BtrcWaylandGPUView *view);
void *btrcWaylandGPUViewSurface(BtrcWaylandGPUView *view);
bool btrcWaylandGPUViewPlaceBelowParent(BtrcWaylandGPUView *view);
bool btrcWaylandGPUViewMove(BtrcWaylandGPUView *view, int x, int y);
void btrcWaylandGPUViewDestroy(BtrcWaylandGPUView *view);

#endif
