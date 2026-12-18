/* btrc-native-justification: abi — shared by the GTK and Qt toolkit modules, which build only native sources. */
/* The display link of a toolkit window's GPU surface on Wayland, on a
 * thread of its own. While the surface presents, each beat is the
 * compositor's word that its last frame is on screen; while it presents
 * nothing, a clock beats at the refresh rate instead. GTK and Qt never see
 * these beats, so their main loops do no work for them: the frame callback
 * is read on this thread, on an event queue of its own, and the owner's
 * beat function runs there too, where it may push an event to the shim's
 * queue, which any thread may do. This file compiles as C11 and as C++20. */
#ifndef BTRC_TOOLKIT_WAYLAND_FRAMES_H
#define BTRC_TOOLKIT_WAYLAND_FRAMES_H

struct wl_display;
struct wl_surface;

/* Inside the module only: hidden, like the shim's functions there. */
#pragma GCC visibility push(hidden)

typedef struct BtrcWaylandFrames BtrcWaylandFrames;

/* Runs on the frames' thread for each beat, with its monotonic time in
 * nanoseconds. */
typedef void (*BtrcWaylandPresentedFn)(void* owner, unsigned long long heardNs);

/* NULL when the thread cannot start. */
BtrcWaylandFrames* btrcWaylandFramesNew(struct wl_display* display, struct wl_surface* surface, BtrcWaylandPresentedFn presented, void* owner);
/* Asks to hear when the surface's next commit is on screen, once: a watch
 * already asked for stands. Any thread, the presented function's included. */
void btrcWaylandFramesWatch(BtrcWaylandFrames* frames);
/* Starts the beat with a refresh of `periodNs`, or stops it with 0. While
 * the surface presents, the compositor sets the pace; the clock beats once
 * a refresh and a half passes without a present, then once a refresh. Any
 * thread. */
void btrcWaylandFramesSetPeriod(BtrcWaylandFrames* frames, unsigned long long periodNs);
/* Stops the thread: no beat function runs once this returns. Call it
 * before the surface is destroyed, and not from the presented function. */
void btrcWaylandFramesFree(BtrcWaylandFrames* frames);

#pragma GCC visibility pop

#endif
