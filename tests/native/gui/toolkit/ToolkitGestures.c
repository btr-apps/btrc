/* A touchpad's scrolling, pinch, swipe and hold through a real toolkit
 * module, in a private headless session. Run as `ToolkitGestures <toolkit>`
 * with BTRC_UI_TOOLKIT_PATH naming where the module is.
 *
 * A headless compositor has no touchpad, and neither GTK nor Qt can be
 * handed one's events. They are made here, in this process, at the
 * toolkit's own Wayland objects: this program stands in for
 * wl_proxy_add_listener, so it learns the listener each toolkit gives its
 * wl_pointer and pointer gestures, and then calls those listeners as
 * libwayland would for a compositor's events. The pointer itself is put
 * over the window by the conformance probe's real input, so the toolkit has
 * the pointer's focus as it would under a person's hand. Each part prints
 * one PASS line; a failure says what on stderr. */
#include <dlfcn.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wayland-client.h>
#include "FakeToolkit.h"
#include "Shim/ShimSelection.h"
#include "../conformance/probes/shim/ShimProbe.h"

static int failures = 0;

static void expect(bool condition, const char* what) {
	if (!condition) {
		fprintf(stderr, "FAIL: %s\n", what);
		failures++;
	}
}

/* The listeners of pointer-gestures-unstable-v1's objects, in the order
 * the protocol defines their events. */
typedef struct PinchListener {
	void (*begin)(void* data, void* pinch, uint32_t serial, uint32_t time, struct wl_surface* surface, uint32_t fingers);
	void (*update)(void* data, void* pinch, uint32_t time, wl_fixed_t dx, wl_fixed_t dy, wl_fixed_t scale, wl_fixed_t rotation);
	void (*end)(void* data, void* pinch, uint32_t serial, uint32_t time, int32_t cancelled);
} PinchListener;

typedef struct SwipeListener {
	void (*begin)(void* data, void* swipe, uint32_t serial, uint32_t time, struct wl_surface* surface, uint32_t fingers);
	void (*update)(void* data, void* swipe, uint32_t time, wl_fixed_t dx, wl_fixed_t dy);
	void (*end)(void* data, void* swipe, uint32_t serial, uint32_t time, int32_t cancelled);
} SwipeListener;

typedef struct HoldListener {
	void (*begin)(void* data, void* hold, uint32_t serial, uint32_t time, struct wl_surface* surface, uint32_t fingers);
	void (*end)(void* data, void* hold, uint32_t serial, uint32_t time, int32_t cancelled);
} HoldListener;

/* The toolkit's listeners, as it gave them to libwayland. */
typedef struct Hooked {
	struct wl_proxy* proxy;
	const void* listener;
	void* data;
} Hooked;

enum { HOOKED_CAPACITY = 8 };
static Hooked pointers[HOOKED_CAPACITY];
static int pointerCount;
static Hooked pinches[HOOKED_CAPACITY];
static int pinchCount;
static Hooked swipes[HOOKED_CAPACITY];
static int swipeCount;
static Hooked holds[HOOKED_CAPACITY];
static int holdCount;
/* Each wl_pointer's listener, with its enter replaced by one that notes
 * the surface the pointer is over. */
static struct wl_pointer_listener wrapped[HOOKED_CAPACITY];
static const Hooked* focus;
static struct wl_surface* focusSurface;

static const Hooked* find(const Hooked* hooked, int count, const void* proxy) {
	for (int index = 0; index < count; index++) {
		if (hooked[index].proxy == proxy) { return &hooked[index]; }
	}
	return NULL;
}

static void onEnter(void* data, struct wl_pointer* pointer, uint32_t serial, struct wl_surface* surface, wl_fixed_t x, wl_fixed_t y) {
	const Hooked* hooked = find(pointers, pointerCount, pointer);
	if (hooked == NULL) { return; }
	focus = hooked;
	focusSurface = surface;
	((const struct wl_pointer_listener*)hooked->listener)->enter(data, pointer, serial, surface, x, y);
}

static void remember(Hooked* hooked, int* count, struct wl_proxy* proxy, const void* listener, void* data) {
	if (*count == HOOKED_CAPACITY) { return; }
	hooked[*count] = (Hooked){proxy, listener, data};
	(*count)++;
}

typedef int (*AddListener)(struct wl_proxy*, void (**)(void), void*);

int wl_proxy_add_listener(struct wl_proxy* proxy, void (**implementation)(void), void* data) {
	static AddListener real;
	if (real == NULL) { *(void**)&real = dlsym(RTLD_NEXT, "wl_proxy_add_listener"); }
	const char* name = wl_proxy_get_class(proxy);
	if (strcmp(name, "wl_pointer") == 0 && pointerCount < HOOKED_CAPACITY) {
		struct wl_pointer_listener* wrapper = &wrapped[pointerCount];
		memcpy(wrapper, implementation, sizeof *wrapper);
		wrapper->enter = onEnter;
		remember(pointers, &pointerCount, proxy, implementation, data);
		return real(proxy, (void (**)(void))wrapper, data);
	}
	if (strcmp(name, "zwp_pointer_gesture_pinch_v1") == 0) { remember(pinches, &pinchCount, proxy, implementation, data); }
	if (strcmp(name, "zwp_pointer_gesture_swipe_v1") == 0) { remember(swipes, &swipeCount, proxy, implementation, data); }
	if (strcmp(name, "zwp_pointer_gesture_hold_v1") == 0) { remember(holds, &holdCount, proxy, implementation, data); }
	return real(proxy, implementation, data);
}

/* The toolkit's gesture objects of the pointer's seat: the last made. */
static const Hooked* last(const Hooked* hooked, int count) { return count == 0 ? NULL : &hooked[count - 1]; }

/* Events seen since the last forget. */
enum { SEEN_CAPACITY = 1024 };
static BtrcShimEvent seen[SEEN_CAPACITY];
static int seenCount = 0;

static void forget(void) { seenCount = 0; }

static void pump(int milliseconds) {
	unsigned long long until = btrcShimTicksNS() + (unsigned long long)milliseconds * 1000000ull;
	BtrcShimEvent event;
	while (btrcShimTicksNS() < until) {
		if (btrcShimWaitEvent(&event, 4) > 0 && seenCount < SEEN_CAPACITY) {
			seen[seenCount] = event;
			seen[seenCount].text = NULL;
			seenCount++;
		}
	}
}

static uint32_t now(void) { return (uint32_t)(btrcShimTicksNS() / 1000000ull); }

/* GTK can combine several pointer frames before its next dispatch. Let
 * each move reach the window before sending the next one. */
static bool waitForScrollMove(int first, double dy) {
	unsigned long long deadline = btrcShimTicksNS() + 250000000ull;
	do {
		pump(8);
		while (first < seenCount) {
			const BtrcShimEvent* event = &seen[first++];
			if (event->type == BTRC_SHIM_EVENT_MOUSE_WHEEL &&
				event->data2 == BTRC_SHIM_SCROLL_PHASES(BTRC_SHIM_SCROLL_CHANGED, BTRC_SHIM_SCROLL_NONE)) {
				dy -= event->wheelY;
				if (fabs(dy) < 0.5) { return true; }
			}
		}
	} while (btrcShimTicksNS() < deadline);
	return false;
}

/* A touchpad scroll: the fingers move down the pad, then lift. */
static void scroll(void) {
	const struct wl_pointer_listener* pointer = focus->listener;
	struct wl_pointer* proxy = (struct wl_pointer*)focus->proxy;
	const int steps = 12;
	const double distance = 14.0;
	forget();
	for (int step = 0; step < steps; step++) {
		int first = seenCount;
		pointer->axis_source(focus->data, proxy, WL_POINTER_AXIS_SOURCE_FINGER);
		pointer->axis(focus->data, proxy, now(), WL_POINTER_AXIS_VERTICAL_SCROLL, wl_fixed_from_double(distance));
		pointer->frame(focus->data, proxy);
		expect(waitForScrollMove(first, -distance), "the window receives the finger movement");
	}
	pointer->axis_source(focus->data, proxy, WL_POINTER_AXIS_SOURCE_FINGER);
	pointer->axis_stop(focus->data, proxy, now(), WL_POINTER_AXIS_VERTICAL_SCROLL);
	pointer->frame(focus->data, proxy);
	pump(2500);
	int began = 0, changed = 0, ended = 0, momentumBegan = 0, momentumChanged = 0, momentumEnded = 0, order = 0;
	double fingers = 0.0, momentum = 0.0;
	bool precise = true;
	for (int index = 0; index < seenCount; index++) {
		const BtrcShimEvent* event = &seen[index];
		if (event->type != BTRC_SHIM_EVENT_MOUSE_WHEEL) { continue; }
		int phase = event->data2 & 255;
		int after = (event->data2 >> 8) & 255;
		if (getenv("BTRC_GESTURES_TRACE") != NULL && (phase != BTRC_SHIM_SCROLL_CHANGED || index < 3) && after != BTRC_SHIM_SCROLL_CHANGED) { fprintf(stderr, "wheel %d: phase %d momentum %d dy %.1f\n", index, phase, after, event->wheelY); }
		precise = precise && event->data1 == 1;
		if (phase == BTRC_SHIM_SCROLL_BEGAN) { began++; order = order == 0 ? 1 : -1; }
		if (phase == BTRC_SHIM_SCROLL_CHANGED) { changed++; fingers += event->wheelY; if (order != 1) { order = -1; } }
		if (phase == BTRC_SHIM_SCROLL_ENDED) { ended++; order = order == 1 ? 2 : -1; }
		if (after == BTRC_SHIM_SCROLL_BEGAN) { momentumBegan++; momentum += event->wheelY; order = order == 2 ? 3 : -1; }
		if (after == BTRC_SHIM_SCROLL_CHANGED) { momentumChanged++; momentum += event->wheelY; if (order != 3) { order = -1; } }
		if (after == BTRC_SHIM_SCROLL_ENDED) { momentumEnded++; order = order == 3 ? 4 : -1; }
	}
	if (getenv("BTRC_GESTURES_TRACE") != NULL) { fprintf(stderr, "scroll: began %d changed %d ended %d momentum %d %d %d fingers %.1f momentum %.1f order %d\n", began, changed, ended, momentumBegan, momentumChanged, momentumEnded, fingers, momentum, order); }
	expect(began == 1 && ended == 1, "the fingers' scroll begins and ends once");
	expect(changed >= steps, "each move of the fingers changes the scroll");
	expect(fabs(fingers + steps * distance) < 1.0, "the fingers move the content their distance, away from the user");
	expect(momentumBegan == 1 && momentumEnded == 1 && momentumChanged >= 5, "momentum follows the lift, frame by frame, and ends");
	expect(momentum < -20.0, "momentum carries on the way the fingers went");
	expect(order == 4, "the phases come in order: begin, changes, end, then the momentum's");
	expect(precise, "a touchpad's scroll is in points");
	forget();
	pump(300);
	int after = 0;
	for (int index = 0; index < seenCount; index++) { after += seen[index].type == BTRC_SHIM_EVENT_MOUSE_WHEEL; }
	expect(after == 0, "nothing scrolls once the momentum ends");
	printf("PASS touchpad scroll\n");
}

/* The gesture events of `kind` seen: the phases in order, and the last. */
static int gestures(unsigned int kind, unsigned int* phases, int capacity, BtrcShimEvent* final) {
	int count = 0;
	for (int index = 0; index < seenCount; index++) {
		const BtrcShimEvent* event = &seen[index];
		if (event->type != BTRC_SHIM_EVENT_TOUCH_GESTURE || event->gestureKind != kind) { continue; }
		if (count < capacity) { phases[count] = event->gesturePhase; }
		count++;
		*final = *event;
	}
	return count;
}

static bool ordered(const unsigned int* phases, int count) {
	if (count < 3 || phases[0] != 1u || phases[count - 1] != 3u) { return false; }
	for (int index = 1; index < count - 1; index++) {
		if (phases[index] != 2u) { return false; }
	}
	return true;
}

/* Two fingers spread to 1.3 times apart, turning 15 degrees clockwise. */
static void pinch(void) {
	const Hooked* hooked = last(pinches, pinchCount);
	expect(hooked != NULL, "the toolkit listens for pinches");
	if (hooked == NULL) { return; }
	const PinchListener* listener = hooked->listener;
	void* proxy = hooked->proxy;
	forget();
	listener->begin(hooked->data, proxy, 1u, now(), focusSurface, 2u);
	pump(10);
	for (int step = 1; step <= 3; step++) {
		listener->update(hooked->data, proxy, now(), wl_fixed_from_double(2.0), wl_fixed_from_double(0.0), wl_fixed_from_double(1.0 + 0.1 * step), wl_fixed_from_double(5.0));
		pump(10);
	}
	listener->end(hooked->data, proxy, 2u, now(), 0);
	pump(200);
	unsigned int phases[64];
	BtrcShimEvent final = {0};
	int count = gestures(2u, phases, 64, &final);
	if (getenv("BTRC_GESTURES_TRACE") != NULL) { fprintf(stderr, "pinch: %d events, last phase %u scale %.3f rotation %.3f x %.1f fingers %u\n", count, final.gesturePhase, final.gestureScale, final.gestureRotation, final.gestureX, final.gestureFingers); }
	expect(count <= 64 && ordered(phases, count), "a pinch begins, changes and ends");
	expect(fabs(final.gestureScale - 1.3) < 0.01, "the pinch's scale is from its beginning");
	expect(fabs(final.gestureRotation + 15.0 * 3.14159265358979323846 / 180.0) < 0.01, "a clockwise turn is a negative rotation in radians");
	expect(final.gestureFingers == 2u, "the pinch has two fingers");
	printf("PASS touchpad pinch\n");
}

/* Three fingers sweep 80 points right. */
static void swipe(void) {
	const Hooked* hooked = last(swipes, swipeCount);
	expect(hooked != NULL, "the toolkit listens for swipes");
	if (hooked == NULL) { return; }
	const SwipeListener* listener = hooked->listener;
	void* proxy = hooked->proxy;
	forget();
	listener->begin(hooked->data, proxy, 3u, now(), focusSurface, 3u);
	pump(10);
	for (int step = 0; step < 4; step++) {
		listener->update(hooked->data, proxy, now(), wl_fixed_from_double(20.0), wl_fixed_from_double(0.0));
		pump(10);
	}
	listener->end(hooked->data, proxy, 4u, now(), 0);
	pump(200);
	unsigned int phases[64];
	BtrcShimEvent final = {0};
	int count = gestures(1u, phases, 64, &final);
	if (getenv("BTRC_GESTURES_TRACE") != NULL) { fprintf(stderr, "swipe: %d events, last phase %u x %.1f y %.1f fingers %u\n", count, final.gesturePhase, final.gestureX, final.gestureY, final.gestureFingers); }
	expect(count <= 64 && ordered(phases, count), "a swipe begins, changes and ends");
	expect(fabs(final.gestureX - 80.0) < 0.5 && fabs(final.gestureY) < 0.5, "the swipe's travel is from its beginning");
	expect(final.gestureFingers == 3u, "the swipe has three fingers");
	printf("PASS touchpad swipe\n");
}

/* Fingers rest on the pad, then lift. */
static void hold(void) {
	const Hooked* hooked = last(holds, holdCount);
	expect(hooked != NULL, "the toolkit listens for holds");
	if (hooked == NULL) { return; }
	const HoldListener* listener = hooked->listener;
	void* proxy = hooked->proxy;
	forget();
	listener->begin(hooked->data, proxy, 5u, now(), focusSurface, 2u);
	pump(10);
	listener->end(hooked->data, proxy, 6u, now(), 0);
	pump(200);
	unsigned int phases[8];
	BtrcShimEvent final = {0};
	int count = gestures(3u, phases, 8, &final);
	expect(count == 2 && phases[0] == 1u && phases[1] == 3u, "a hold begins and ends");
	printf("PASS touchpad hold\n");
}

int main(int argc, char** argv) {
	if (argc != 2) {
		fprintf(stderr, "usage: ToolkitGestures <toolkit>\n");
		return 2;
	}
	if (!btrcShimToolkitUse(argv[1]) || !btrcShimInit()) {
		fprintf(stderr, "FAIL: the %s toolkit starts: %s %s\n", argv[1], btrcShimToolkitError(), btrcShimError());
		return 1;
	}
	const char* title = "Gestures";
	BtrcShimWindow* window = btrcShimWindowCreate(title, 640, 480);
	expect(window != NULL && btrcShimWindowShow(window), "a window opens");
	for (int turn = 0; turn < 100 && btrcShimWindowWidth(window) <= 0; turn++) { pump(20); }
	pump(200);
	expect(shimProbeMove(btrcShimWindowId(window), title, 320.0, 240.0) == 1, "the probe puts the pointer over the window");
	pump(100);
	expect(focus != NULL && focusSurface != NULL, "the toolkit's pointer enters the window");
	if (focus == NULL || focusSurface == NULL) { return 1; }
	scroll();
	pinch();
	swipe();
	/* Qt Widgets has no hold gesture. */
	if (strcmp(argv[1], "qt") != 0) { hold(); }
	btrcShimWindowDestroy(window);
	return failures == 0 ? 0 : 1;
}
