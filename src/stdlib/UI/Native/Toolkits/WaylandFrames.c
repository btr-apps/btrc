/* btrc-native-justification: abi — shared by the GTK and Qt toolkit modules, which build only native sources. */
/* The display link on a thread of its own (WaylandFrames.h).
 *
 * The thread reads the display alongside GTK or Qt, as libwayland lets
 * several threads do: each prepares to read its own queue, and the events
 * go to the queue of their object. Its queue holds only the frame
 * callbacks asked for through a wrapper of the surface. A lock keeps the
 * callback's creation, its dispatch and its destruction apart; the beat
 * function runs outside it, so it may ask again. The clock is poll's
 * timeout. */
#if !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#include "WaylandFrames.h"
#include "../Shim/Shim.h"
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdlib.h>
#include <unistd.h>
#include <wayland-client.h>

static unsigned long long framePeriod(BtrcWaylandFrames* frames);
static bool frameStopping(BtrcWaylandFrames* frames);
static unsigned long long dispatchLocked(BtrcWaylandFrames* frames);
static void presentBeat(BtrcWaylandFrames* frames, unsigned long long at);
static int waitForFrames(struct wl_display* display, int wake, int milliseconds);
static void drain(int descriptor);
#include "WaylandFramesPolicy.generated.h"

struct BtrcWaylandFrames {
	WaylandFrameClock clock;
	pthread_t thread;
	pthread_mutex_t lock;
	unsigned long long period;
	bool stopping;
	struct wl_callback* pending;
	/* Heard during the dispatch in progress, for the beat function. */
	unsigned long long heard;
	BtrcWaylandPresentedFn presented;
	void* owner;
};

static void onDone(void* data, struct wl_callback* callback, uint32_t time) {
	BtrcWaylandFrames* frames = (BtrcWaylandFrames*)data;
	(void)time;
	wl_callback_destroy(callback);
	frames->pending = NULL;
	frames->heard = btrcShimTicksNS();
}

static const struct wl_callback_listener doneListener = {onDone};

static unsigned long long framePeriod(BtrcWaylandFrames* frames) { return __atomic_load_n(&frames->period, __ATOMIC_ACQUIRE); }

static bool frameStopping(BtrcWaylandFrames* frames) { return __atomic_load_n(&frames->stopping, __ATOMIC_ACQUIRE); }

static void presentBeat(BtrcWaylandFrames* frames, unsigned long long at) { frames->presented(frames->owner, at); }

/* Only dispatch holds the lock. The owner's callback can ask for another frame. */
static unsigned long long dispatchLocked(BtrcWaylandFrames* frames) {
	pthread_mutex_lock(&frames->lock);
	frames->heard = 0;
	wl_display_dispatch_queue_pending(frames->clock.display, frames->clock.queue);
	unsigned long long heard = frames->stopping || framePeriod(frames) == 0 ? 0 : frames->heard;
	pthread_mutex_unlock(&frames->lock);
	return heard;
}

static void drain(int descriptor) {
	char bytes[16];
	while (read(descriptor, bytes, sizeof bytes) > 0) {}
}

static int waitForFrames(struct wl_display* display, int wake, int milliseconds) {
	struct pollfd fds[2] = {{wake, POLLIN, 0}, {display == NULL ? -1 : wl_display_get_fd(display), POLLIN, 0}};
	int ready = poll(fds, display == NULL ? 1 : 2, milliseconds);
	if (ready < 0) { return errno == EINTR ? FRAME_RETRY : FRAME_STOP; }
	if (ready == 0) { return FRAME_RETRY; }
	if (fds[0].revents != 0) { return FRAME_WAKE; }
	if (fds[1].revents & POLLIN) { return FRAME_READ; }
	return (fds[1].revents & (POLLERR | POLLHUP | POLLNVAL)) != 0 ? FRAME_STOP : FRAME_RETRY;
}

static void* run(void* data) {
	BtrcWaylandFrames* frames = (BtrcWaylandFrames*)data;
	runFrameClock(frames, &frames->clock);
	return NULL;
}

static void wake(BtrcWaylandFrames* frames) {
	char byte = 1;
	while (write(frames->clock.wake[1], &byte, 1) < 0 && errno == EINTR) {}
}

BtrcWaylandFrames* btrcWaylandFramesNew(struct wl_display* display, struct wl_surface* surface, BtrcWaylandPresentedFn presented, void* owner) {
	BtrcWaylandFrames* frames = (BtrcWaylandFrames*)calloc(1, sizeof *frames);
	if (frames == NULL) { return NULL; }
	frames->presented = presented;
	frames->owner = owner;
	if (pipe2(frames->clock.wake, O_CLOEXEC | O_NONBLOCK) != 0) {
		free(frames);
		return NULL;
	}
	if (!initFrameClock(&frames->clock, display, surface)) {
		free(frames);
		return NULL;
	}
	int initialized = pthread_mutex_init(&frames->lock, NULL);
	if (initialized != 0 || pthread_create(&frames->thread, NULL, run, frames) != 0) {
		if (initialized == 0) { pthread_mutex_destroy(&frames->lock); }
		releaseFrameClock(&frames->clock);
		free(frames);
		return NULL;
	}
	pthread_setname_np(frames->thread, "btrc-frames");
	return frames;
}

void btrcWaylandFramesWatch(BtrcWaylandFrames* frames) {
	if (frames == NULL) { return; }
	pthread_mutex_lock(&frames->lock);
	if (frames->pending == NULL && !frames->stopping) {
		frames->pending = wl_surface_frame(frames->clock.surface);
		if (frames->pending != NULL) { wl_callback_add_listener(frames->pending, &doneListener, frames); }
	}
	pthread_mutex_unlock(&frames->lock);
}

void btrcWaylandFramesSetPeriod(BtrcWaylandFrames* frames, unsigned long long periodNs) {
	if (frames == NULL) { return; }
	unsigned long long was = __atomic_exchange_n(&frames->period, periodNs, __ATOMIC_ACQ_REL);
	if (was != periodNs) { wake(frames); }
}

void btrcWaylandFramesFree(BtrcWaylandFrames* frames) {
	if (frames == NULL) { return; }
	pthread_mutex_lock(&frames->lock);
	__atomic_store_n(&frames->stopping, true, __ATOMIC_RELEASE);
	if (frames->pending != NULL) {
		wl_callback_destroy(frames->pending);
		frames->pending = NULL;
	}
	pthread_mutex_unlock(&frames->lock);
	wake(frames);
	pthread_join(frames->thread, NULL);
	pthread_mutex_destroy(&frames->lock);
	releaseFrameClock(&frames->clock);
	free(frames);
}
