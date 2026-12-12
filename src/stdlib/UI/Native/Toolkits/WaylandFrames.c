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

struct BtrcWaylandFrames {
	struct wl_display* display;
	struct wl_event_queue* queue;
	struct wl_surface* surface;
	pthread_t thread;
	pthread_mutex_t lock;
	/* Written to stop the thread or to start its clock. */
	int wake[2];
	unsigned long long period;
	/* The last beat, and whether the compositor gave it. */
	unsigned long long lastBeat;
	bool lastHeard;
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

static void beat(BtrcWaylandFrames* frames, unsigned long long at, bool heard) {
	frames->lastBeat = at;
	frames->lastHeard = heard;
	frames->presented(frames->owner, at);
}

/* Dispatches what has arrived, then beats outside the lock. */
static void dispatch(BtrcWaylandFrames* frames) {
	pthread_mutex_lock(&frames->lock);
	frames->heard = 0;
	wl_display_dispatch_queue_pending(frames->display, frames->queue);
	unsigned long long heard = frames->heard;
	bool beating = !frames->stopping && __atomic_load_n(&frames->period, __ATOMIC_ACQUIRE) != 0;
	pthread_mutex_unlock(&frames->lock);
	if (heard != 0 && beating) { beat(frames, heard, true); }
}

/* Milliseconds until the clock beats, -1 when it is stopped; beats when
 * it is due. */
static int clockWait(BtrcWaylandFrames* frames) {
	unsigned long long period = __atomic_load_n(&frames->period, __ATOMIC_ACQUIRE);
	if (period == 0) { return -1; }
	unsigned long long due = frames->lastBeat + (frames->lastHeard ? period + period / 2 : period);
	unsigned long long now = btrcShimTicksNS();
	if (frames->lastBeat == 0 || now >= due) {
		beat(frames, now, false);
		due = now + period;
	}
	return (int)((due - now + 999999ULL) / 1000000ULL);
}

static void drain(int descriptor) {
	char bytes[16];
	while (read(descriptor, bytes, sizeof bytes) > 0) {}
}

/* Waits on the wake pipe alone; true unless the thread is to stop. */
static bool idle(BtrcWaylandFrames* frames) {
	struct pollfd wakeFd = {frames->wake[0], POLLIN, 0};
	if (poll(&wakeFd, 1, -1) < 0 && errno != EINTR) { return false; }
	drain(frames->wake[0]);
	return !__atomic_load_n(&frames->stopping, __ATOMIC_ACQUIRE);
}

static void* run(void* data) {
	BtrcWaylandFrames* frames = (BtrcWaylandFrames*)data;
	for (;;) {
		/* With the beat stopped nothing here is wanted: the thread is no reader of the display, so
		 * it neither wakes for others' events nor holds their reads up. */
		if (__atomic_load_n(&frames->period, __ATOMIC_ACQUIRE) == 0) {
			if (!idle(frames)) { break; }
			continue;
		}
		while (wl_display_prepare_read_queue(frames->display, frames->queue) != 0) { dispatch(frames); }
		wl_display_flush(frames->display);
		struct pollfd fds[2] = {{wl_display_get_fd(frames->display), POLLIN, 0}, {frames->wake[0], POLLIN, 0}};
		int ready = poll(fds, 2, clockWait(frames));
		if (ready <= 0) {
			wl_display_cancel_read(frames->display);
			if (ready == 0 || errno == EINTR) { continue; }
			break;
		}
		if (fds[1].revents != 0) {
			wl_display_cancel_read(frames->display);
			drain(frames->wake[0]);
			if (__atomic_load_n(&frames->stopping, __ATOMIC_ACQUIRE)) { break; }
			continue;
		}
		if ((fds[0].revents & POLLIN) == 0) {
			wl_display_cancel_read(frames->display);
			if ((fds[0].revents & (POLLERR | POLLHUP)) != 0) { break; }
			continue;
		}
		if (wl_display_read_events(frames->display) < 0) { break; }
		dispatch(frames);
	}
	return NULL;
}

static void wake(BtrcWaylandFrames* frames) {
	char byte = 1;
	while (write(frames->wake[1], &byte, 1) < 0 && errno == EINTR) {}
}

BtrcWaylandFrames* btrcWaylandFramesNew(struct wl_display* display, struct wl_surface* surface, BtrcWaylandPresentedFn presented, void* owner) {
	BtrcWaylandFrames* frames = (BtrcWaylandFrames*)calloc(1, sizeof *frames);
	if (frames == NULL) { return NULL; }
	frames->display = display;
	frames->presented = presented;
	frames->owner = owner;
	if (pipe2(frames->wake, O_CLOEXEC | O_NONBLOCK) != 0) {
		free(frames);
		return NULL;
	}
	frames->queue = wl_display_create_queue(display);
	frames->surface = (struct wl_surface*)wl_proxy_create_wrapper(surface);
	if (frames->queue == NULL || frames->surface == NULL) {
		if (frames->surface != NULL) { wl_proxy_wrapper_destroy(frames->surface); }
		if (frames->queue != NULL) { wl_event_queue_destroy(frames->queue); }
		close(frames->wake[0]);
		close(frames->wake[1]);
		free(frames);
		return NULL;
	}
	wl_proxy_set_queue((struct wl_proxy*)frames->surface, frames->queue);
	pthread_mutex_init(&frames->lock, NULL);
	if (pthread_create(&frames->thread, NULL, run, frames) != 0) {
		pthread_mutex_destroy(&frames->lock);
		wl_proxy_wrapper_destroy(frames->surface);
		wl_event_queue_destroy(frames->queue);
		close(frames->wake[0]);
		close(frames->wake[1]);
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
		frames->pending = wl_surface_frame(frames->surface);
		wl_callback_add_listener(frames->pending, &doneListener, frames);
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
	wl_proxy_wrapper_destroy(frames->surface);
	wl_event_queue_destroy(frames->queue);
	close(frames->wake[0]);
	close(frames->wake[1]);
	free(frames);
}
