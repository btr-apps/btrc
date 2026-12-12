/* Frame pacing and the cost of a real toolkit module's display link, in a
 * private headless session. Run as `ToolkitFrames <toolkit>
 * paced|uncapped|<rate> [seconds]` with BTRC_UI_TOOLKIT_PATH naming where
 * the module is. The conformance suite also runs `ToolkitFrames <toolkit>
 * visibility full.ppm partial.ppm restored.ppm` on its private display.
 *
 * The window's GPU surface (Shim/ShimSurface.h) is given frames here as a
 * GPU driver's swapchain would give them, in shared-memory buffers made
 * ahead, so the frames themselves cost next to nothing:
 *
 *   paced     one frame for each BTRC_SHIM_EVENT_DISPLAY_FRAME, committed on
 *             the main thread as BTRC's renderer does;
 *   uncapped  frames as fast as the compositor takes them, from a thread of
 *             their own, with the display link running beside them;
 *   <rate>    the same at most `rate` frames a second, as a GPU would make
 *             them uncapped.
 *
 * wp_presentation says when each frame reached the screen. A frame is
 * dropped when the gap since the one before is more than a refresh and a
 * half: the refresh is BTRC_FRAMES_HZ when set, else the compositor's, else
 * the median gap. A headless compositor starts its next frame a refresh
 * after its last one ends, so its frames come a little slower than the
 * rate it is set to. In paced mode the harness also times each frame event
 * from the beat to the commit that answers it. The toolkit's cost is the CPU time of every thread but the
 * producer's: in uncapped mode the main thread does nothing else; in
 * paced mode it also commits each frame, a few microseconds.
 *
 * The output's refresh is the session's: set it before, for example with
 * `wlr-randr --output HEADLESS-1 --custom-mode 1280x1024@240Hz`. */
#include <dirent.h>
#include <math.h>
#include <pthread.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include "FakeToolkit.h"
#include "Shim/ShimSelection.h"
#include "Shim/ShimSurface.h"

const BtrcShimToolkit btrcShimBuiltinToolkit = {
	.size = sizeof(BtrcShimToolkit),
	.abiVersion = BTRC_SHIM_TOOLKIT_ABI,
	.name = "fake",
	.probe = NULL,
	.core = &fakeCore,
	.controls = &fakeControls,
	.surface = &fakeSurface,
	.canvas = &fakeCanvas,
	.material = NULL,
	.sharedFrame = &fakeSharedFrame,
	.accessibility = NULL,
	.external = NULL,
	.portal = &fakePortal,
};

/* presentation-time.xml, requests and events in opcode order. */
static const struct wl_interface* noTypes[8];
static const struct wl_interface feedbackInterface;
static const struct wl_interface* feedbackTypes[] = {&wl_surface_interface, &feedbackInterface};
static const struct wl_message presentationRequests[] = {{"destroy", "", NULL}, {"feedback", "on", feedbackTypes}};
static const struct wl_message presentationEvents[] = {{"clock_id", "u", noTypes}};
static const struct wl_interface presentationInterface = {"wp_presentation", 1, 2, presentationRequests, 1, presentationEvents};
static const struct wl_interface* outputTypes[] = {&wl_output_interface};
static const struct wl_message feedbackEvents[] = {{"sync_output", "o", outputTypes}, {"presented", "uuuuuuu", noTypes}, {"discarded", "", NULL}};
static const struct wl_interface feedbackInterface = {"wp_presentation_feedback", 1, 0, NULL, 3, feedbackEvents};

typedef struct FeedbackListener {
	void (*syncOutput)(void* data, struct wl_proxy* feedback, struct wl_output* output);
	void (*presented)(void* data, struct wl_proxy* feedback, uint32_t secondsHigh, uint32_t secondsLow, uint32_t nanoseconds, uint32_t refresh, uint32_t sequenceHigh, uint32_t sequenceLow, uint32_t flags);
	void (*discarded)(void* data, struct wl_proxy* feedback);
} FeedbackListener;

enum { BUFFERS = 4, PRESENTED_CAPACITY = 1 << 16 };

typedef struct Buffer {
	struct wl_buffer* buffer;
	int busy;
} Buffer;

static struct wl_display* display;
static struct wl_event_queue* queue;
static struct wl_surface* surface;
static struct wl_shm* shm;
static struct wl_proxy* presentation;
static Buffer buffers[BUFFERS];
static int next;
static volatile int running = 1;
static volatile int measuring = 0;
static unsigned long long commits;
static unsigned long long starved;
static unsigned long long discarded;
static unsigned long long refreshNs;
static double presented[PRESENTED_CAPACITY];
static int presentedCount;
/* Paced mode: microseconds from each beat to its commit. */
static double answered[PRESENTED_CAPACITY];
static int answeredCount;

static int byValue(const void* a, const void* b) {
	double x = *(const double*)a;
	double y = *(const double*)b;
	return x < y ? -1 : x > y ? 1 : 0;
}

/* The value `share` of the way up the sorted values. */
static double rank(double* values, int count, double share) {
	if (count == 0) { return 0.0; }
	qsort(values, (size_t)count, sizeof *values, byValue);
	int index = (int)(share * (count - 1) + 0.5);
	return values[index];
}

static void onGlobal(void* data, struct wl_registry* registry, uint32_t name, const char* interface, uint32_t version) {
	(void)data;
	(void)version;
	if (strcmp(interface, "wl_shm") == 0) { shm = wl_registry_bind(registry, name, &wl_shm_interface, 1); }
	if (strcmp(interface, "wp_presentation") == 0) { presentation = wl_registry_bind(registry, name, &presentationInterface, 1); }
}

static void onGlobalRemoved(void* data, struct wl_registry* registry, uint32_t name) {
	(void)data;
	(void)registry;
	(void)name;
}

static const struct wl_registry_listener registryListener = {onGlobal, onGlobalRemoved};

static void onRelease(void* data, struct wl_buffer* buffer) {
	(void)buffer;
	__atomic_store_n(&((Buffer*)data)->busy, 0, __ATOMIC_RELEASE);
}

static const struct wl_buffer_listener releaseListener = {onRelease};

static void onSyncOutput(void* data, struct wl_proxy* feedback, struct wl_output* output) {
	(void)data;
	(void)feedback;
	(void)output;
}

static void onPresented(void* data, struct wl_proxy* feedback, uint32_t secondsHigh, uint32_t secondsLow, uint32_t nanoseconds, uint32_t refresh, uint32_t sequenceHigh, uint32_t sequenceLow, uint32_t flags) {
	(void)data;
	(void)sequenceHigh;
	(void)sequenceLow;
	(void)flags;
	wl_proxy_destroy(feedback);
	if (refresh != 0) { refreshNs = refresh; }
	if (measuring && presentedCount < PRESENTED_CAPACITY) { presented[presentedCount++] = ((double)secondsHigh * 4294967296.0 + secondsLow) + nanoseconds / 1e9; }
}

static void onDiscarded(void* data, struct wl_proxy* feedback) {
	(void)data;
	wl_proxy_destroy(feedback);
	if (measuring) { discarded++; }
}

static const FeedbackListener feedbackListener = {onSyncOutput, onPresented, onDiscarded};

static bool makeBuffers(int width, int height) {
	int stride = width * 4;
	size_t size = (size_t)stride * (size_t)height;
	int fd = memfd_create("frames", MFD_CLOEXEC);
	if (fd < 0 || ftruncate(fd, (off_t)(size * BUFFERS)) != 0) { return false; }
	uint32_t* pixels = mmap(NULL, size * BUFFERS, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	if (pixels == MAP_FAILED) { return false; }
	struct wl_shm_pool* pool = wl_shm_create_pool(shm, fd, (int32_t)(size * BUFFERS));
	static const uint32_t colors[BUFFERS] = {0xff3060c0u, 0xffc06030u, 0xff30c060u, 0xff606060u};
	for (int index = 0; index < BUFFERS; index++) {
		for (size_t pixel = 0; pixel < size / 4; pixel++) { pixels[index * (size / 4) + pixel] = colors[index]; }
		buffers[index].buffer = wl_shm_pool_create_buffer(pool, (int32_t)(size * (size_t)index), width, height, stride, WL_SHM_FORMAT_XRGB8888);
		wl_buffer_add_listener(buffers[index].buffer, &releaseListener, &buffers[index]);
	}
	wl_shm_pool_destroy(pool);
	close(fd);
	return true;
}

/* Commits the next free buffer; false when the compositor holds them all. */
static bool commit(void) {
	for (int tried = 0; tried < BUFFERS; tried++) {
		Buffer* buffer = &buffers[(next + tried) % BUFFERS];
		if (__atomic_load_n(&buffer->busy, __ATOMIC_ACQUIRE)) { continue; }
		next = (next + tried + 1) % BUFFERS;
		__atomic_store_n(&buffer->busy, 1, __ATOMIC_RELEASE);
		wl_surface_attach(surface, buffer->buffer, 0, 0);
		wl_surface_damage_buffer(surface, 0, 0, INT32_MAX, INT32_MAX);
		struct wl_proxy* feedback = wl_proxy_marshal_flags(presentation, 1, &feedbackInterface, 1, 0, surface, NULL);
		wl_proxy_add_listener(feedback, (void (**)(void))&feedbackListener, NULL);
		wl_surface_commit(surface);
		wl_display_flush(display);
		if (measuring) { commits++; }
		return true;
	}
	if (measuring) { starved++; }
	return false;
}

static double threadSeconds(void) {
	struct timespec now;
	clock_gettime(CLOCK_THREAD_CPUTIME_ID, &now);
	return (double)now.tv_sec + now.tv_nsec / 1e9;
}

static double processSeconds(void) {
	struct timespec now;
	clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &now);
	return (double)now.tv_sec + now.tv_nsec / 1e9;
}

/* Each thread's time on a CPU, from the scheduler's statistics. */
enum { THREADS = 512 };
typedef struct Thread {
	int id;
	char name[32];
	unsigned long long ran;
} Thread;

static int threadsOf(Thread* threads) {
	int count = 0;
	DIR* tasks = opendir("/proc/self/task");
	if (tasks == NULL) { return 0; }
	for (struct dirent* entry = readdir(tasks); entry != NULL && count < THREADS; entry = readdir(tasks)) {
		if (entry->d_name[0] == '.') { continue; }
		char path[96];
		Thread* thread = &threads[count];
		thread->id = atoi(entry->d_name);
		snprintf(path, sizeof path, "/proc/self/task/%d/schedstat", thread->id);
		FILE* file = fopen(path, "r");
		if (file == NULL) { continue; }
		bool read = fscanf(file, "%llu", &thread->ran) == 1;
		fclose(file);
		snprintf(path, sizeof path, "/proc/self/task/%d/comm", thread->id);
		file = fopen(path, "r");
		thread->name[0] = '\0';
		if (file != NULL) {
			if (fgets(thread->name, sizeof thread->name, file) != NULL) { thread->name[strcspn(thread->name, "\n")] = '\0'; }
			fclose(file);
		}
		if (read) { count++; }
	}
	closedir(tasks);
	return count;
}

static Thread threadsBefore[THREADS];
static int threadsBeforeCount;

static double producerSeconds;
static bool uncapped;
/* Nanoseconds between uncapped frames, 0 for none. */
static unsigned long long spacing;

/* Hears releases and presentations, and in uncapped mode makes frames. */
static void* produce(void* data) {
	(void)data;
	double start = threadSeconds();
	double measuredFrom = 0.0;
	bool counted = false;
	unsigned long long due = btrcShimTicksNS();
	while (running) {
		if (measuring && !counted) {
			measuredFrom = threadSeconds();
			counted = true;
		}
		if (uncapped && spacing != 0) {
			unsigned long long now = btrcShimTicksNS();
			if (now < due) {
				unsigned long long wait = due - now;
				if (wl_display_dispatch_queue_timeout(display, queue, &(struct timespec){(time_t)(wait / 1000000000ull), (long)(wait % 1000000000ull)}) < 0) { break; }
				continue;
			}
			due = (now - due > spacing ? now : due) + spacing;
		}
		if (uncapped && commit()) {
			if (wl_display_dispatch_queue_pending(display, queue) < 0) { break; }
			continue;
		}
		if (wl_display_dispatch_queue_timeout(display, queue, &(struct timespec){0, 2000000}) < 0) { break; }
	}
	producerSeconds = threadSeconds() - (counted ? measuredFrom : start);
	return NULL;
}

/* Only the visibility test links a query against the selected toolkit.
 * The pacing benchmark still builds without it. */
extern int toolkitFrameTarget(BtrcShimWindow* window, int x, int y) __attribute__((weak));

/* The compositor sees the actual GPU child under the toolkit window. A
 * driver capture alone could just see the offscreen renderer's picture. */
typedef struct Scene {
	BtrcShimWindow* window;
	BtrcShimControl* background;
	BtrcShimControl* button;
	BtrcShimControl* marker;
	BtrcShimControl* inset;
} Scene;

static void placeScene(Scene* scene, int clipWidth) {
	BtrcShimWindow* window = scene->window;
	btrcShimWindowBeginPlacement(window);
	btrcShimWindowPlace(window, scene->background, 0, 0, 800, 600, 0, 0, 800, 600);
	btrcShimWindowPlace(window, scene->button, 280, 260, 240, 52, 0, 0, 800, 600);
	if (clipWidth > 0) { btrcShimWindowPlaceHole(window, 0, 0, 800, 600, 0, 0, clipWidth, 600); }
	/* The two controls above the hole change order when the hole goes. */
	if (clipWidth == 0) { btrcShimWindowPlace(window, scene->inset, 170, 185, 60, 56, 0, 0, 800, 600); }
	btrcShimWindowPlace(window, scene->marker, 150, 165, 100, 96, 0, 0, 800, 600);
	if (clipWidth > 0) { btrcShimWindowPlace(window, scene->inset, 170, 185, 60, 56, 0, 0, 800, 600); }
	btrcShimWindowEndPlacement(window);
}

static void pump(int milliseconds) {
	unsigned long long until = btrcShimTicksNS() + (unsigned long long)milliseconds * 1000000ull;
	BtrcShimEvent event;
	while (btrcShimTicksNS() < until) { btrcShimWaitEvent(&event, 10); }
}

static bool present(void) {
	int before = presentedCount;
	if (!commit()) { return false; }
	unsigned long long until = btrcShimTicksNS() + 3000000000ull;
	while (presentedCount == before && btrcShimTicksNS() < until) {
		pump(10);
		if (wl_display_roundtrip_queue(display, queue) < 0) { return false; }
	}
	if (presentedCount != before + 1) {
		fprintf(stderr, "FAIL: no presentation feedback for frame %d\n", before + 1);
		return false;
	}
	return true;
}

static bool capture(Scene* scene, char* path) {
	/* Only the middle of this test's centred 800 by 600 window on its
	 * own 1280 by 1024 headless output. */
	BtrcShimWindow* window = scene->window;
	if (btrcShimAutomationWindows() != 1 || btrcShimWindowIsHidden(window) || btrcShimWindowIsMinimized(window) ||
		btrcShimWindowWidth(window) < 720 || btrcShimWindowHeight(window) < 500) { return false; }
	pid_t pid;
	char* arguments[] = {"timeout", "5", "grim", "-g", "320,336 640x352", "-t", "ppm", path, NULL};
	if (posix_spawnp(&pid, "timeout", NULL, NULL, arguments, environ) != 0) { return false; }
	int status = 0;
	return waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0;
}

static bool buttonTarget(Scene* scene, int x, bool exposed) {
	int target = toolkitFrameTarget(scene->window, x, 286);
	if (target == (exposed ? 1 : 0)) { return true; }
	fprintf(stderr, "FAIL: hit test x=%d exposed=%d target=%d\n", x, exposed, target);
	return false;
}

/* A passive control drawn over a button must leave the button reachable. */
static bool passiveControls(Scene* scene) {
	BtrcShimControl* overlays[] = {
		btrcShimLabelCreate(5, "Label"), btrcShimSpinnerCreate(6), btrcShimLevelCreate(7, 0.6, 0.8),
		btrcShimPictureCreate(8), btrcShimFillCreate(9),
	};
	bool passed = true;
	for (size_t index = 0; index < sizeof overlays / sizeof overlays[0]; index++) {
		BtrcShimControl* overlay = overlays[index];
		if (overlay == NULL) { passed = false; continue; }
		btrcShimWindowBeginPlacement(scene->window);
		btrcShimWindowPlace(scene->window, scene->button, 280, 260, 240, 52, 0, 0, 800, 600);
		btrcShimWindowPlace(scene->window, overlay, 280, 260, 240, 52, 0, 0, 800, 600);
		btrcShimWindowEndPlacement(scene->window);
		pump(100);
		if (!buttonTarget(scene, 340, true)) {
			fprintf(stderr, "FAIL: passive control %zu intercepted a hit\n", index + 5);
			passed = false;
		}
		btrcShimControlDestroy(overlay);
	}
	return passed;
}

static bool visibility(Scene* scene, char** paths) {
	measuring = 1;
	btrcShimFillSet(scene->background, 166, 53, 170, 255, 0);
	btrcShimFillSet(scene->marker, 242, 206, 37, 255, 0);
	btrcShimFillSet(scene->inset, 42, 155, 170, 255, 0);
	placeScene(scene, 800);
	if (!present()) { return false; }
	pump(500);
	/* WAYLAND_DEBUG shows every parent and child commit between markers. */
	fprintf(stderr, "BTRC_IDLE_BEGIN\n");
	pump(400);
	fprintf(stderr, "BTRC_LAYOUT_BEGIN\n");
	for (int turn = 0; turn < 16; turn++) {
		placeScene(scene, 800);
		pump(25);
	}
	fprintf(stderr, "BTRC_LAYOUT_END\n");
	if (!capture(scene, paths[0]) || !buttonTarget(scene, 340, false)) { return false; }
	if (!btrcShimWindowHide(scene->window)) { return false; }
	pump(100);
	if (!btrcShimWindowShow(scene->window)) { return false; }
	pump(300);
	placeScene(scene, 400);
	if (!present()) { return false; }
	pump(200);
	if (!capture(scene, paths[1]) || !buttonTarget(scene, 340, false) || !buttonTarget(scene, 460, true)) { return false; }
	placeScene(scene, 0);
	pump(200);
	return capture(scene, paths[2]) && buttonTarget(scene, 340, true) && passiveControls(scene);
}

int main(int argc, char** argv) {
	if (argc < 3) {
		fprintf(stderr, "usage: ToolkitFrames <toolkit> paced|uncapped|<rate> [seconds] | visibility full.ppm partial.ppm restored.ppm\n");
		return 2;
	}
	bool checkVisibility = strcmp(argv[2], "visibility") == 0;
	if (checkVisibility) {
		const char* session = getenv("BTRC_UI_PRIVATE_SESSION");
		const char* socket = getenv("WAYLAND_DISPLAY");
		const char* runtime = getenv("XDG_RUNTIME_DIR");
		if (argc != 6 || toolkitFrameTarget == NULL || session == NULL || strcmp(session, "1") != 0 ||
			socket == NULL || strcmp(socket, "wayland-0") != 0 || getenv("WAYLAND_SOCKET") != NULL || getenv("DISPLAY") != NULL ||
			runtime == NULL || strstr(runtime, "/btrc-headless.") == NULL) {
			fprintf(stderr, "visibility requires three output paths and the private headless Wayland session\n");
			return 2;
		}
	}
	uncapped = strcmp(argv[2], "paced") != 0;
	double rate = atof(argv[2]);
	spacing = rate > 0.0 ? (unsigned long long)(1e9 / rate) : 0;
	double seconds = argc > 3 ? atof(argv[3]) : 5.0;
	if (!btrcShimToolkitUse(argv[1]) || !btrcShimInit()) {
		fprintf(stderr, "FAIL: the %s toolkit starts: %s %s\n", argv[1], btrcShimToolkitError(), btrcShimError());
		return 1;
	}
	BtrcShimWindow* window = btrcShimWindowCreate("Frames", 800, 600);
	if (window == NULL || !btrcShimWindowShow(window)) { return 1; }
	BtrcShimEvent event;
	for (int turn = 0; turn < 200 && btrcShimWindowWidth(window) <= 0; turn++) { btrcShimWaitEvent(&event, 10); }
	BtrcGpuSurfaceSource source;
	if (!btrcShimWindowSurfaceSource(window, &source) || source.kind != BTRC_GPU_SURFACE_WAYLAND) {
		fprintf(stderr, "FAIL: the window has a Wayland GPU surface\n");
		return 1;
	}
	display = source.first;
	queue = wl_display_create_queue(display);
	struct wl_display* wrapped = wl_proxy_create_wrapper(display);
	wl_proxy_set_queue((struct wl_proxy*)wrapped, queue);
	struct wl_registry* registry = wl_display_get_registry(wrapped);
	wl_registry_add_listener(registry, &registryListener, NULL);
	wl_display_roundtrip_queue(display, queue);
	if (shm == NULL || presentation == NULL) {
		fprintf(stderr, "FAIL: the compositor offers wl_shm and wp_presentation\n");
		return 1;
	}
	surface = wl_proxy_create_wrapper(source.second);
	wl_proxy_set_queue((struct wl_proxy*)surface, queue);
	int width = btrcShimWindowWidth(window);
	int height = btrcShimWindowHeight(window);
	if (!makeBuffers(width, height)) {
		fprintf(stderr, "FAIL: buffers are made\n");
		return 1;
	}
	if (checkVisibility) {
		Scene scene = {window, btrcShimFillCreate(1), btrcShimButtonCreate(2, "Activate"), btrcShimFillCreate(3), btrcShimFillCreate(4)};
		bool passed = scene.background && scene.button && scene.marker && scene.inset && visibility(&scene, argv + 3);
		btrcShimControlDestroy(scene.inset);
		btrcShimControlDestroy(scene.marker);
		btrcShimControlDestroy(scene.button);
		btrcShimControlDestroy(scene.background);
		btrcShimWindowDestroy(window);
		return passed ? 0 : 1;
	}
	pthread_t producer;
	pthread_create(&producer, NULL, produce, NULL);
	pthread_setname_np(producer, "producer");
	btrcShimWindowSetDisplayFrameActive(window, true);
	unsigned long long frameEvents = 0;
	double mainStart = 0.0;
	double processStart = 0.0;
	unsigned long long warmUntil = btrcShimTicksNS() + 1000000000ull;
	unsigned long long until = warmUntil + (unsigned long long)(seconds * 1e9);
	for (;;) {
		unsigned long long now = btrcShimTicksNS();
		if (!measuring && now >= warmUntil) {
			measuring = 1;
			threadsBeforeCount = threadsOf(threadsBefore);
			mainStart = threadSeconds();
			processStart = processSeconds();
		}
		if (now >= until) { break; }
		unsigned long long next = measuring ? until : warmUntil;
		if (btrcShimWaitEvent(&event, (int)((next - now) / 1000000ull) + 1) <= 0) { continue; }
		if (event.type != BTRC_SHIM_EVENT_DISPLAY_FRAME) { continue; }
		if (measuring) { frameEvents++; }
		if (!uncapped) {
			commit();
			if (measuring && answeredCount < PRESENTED_CAPACITY) { answered[answeredCount++] = (btrcShimTicksNS() - event.frameTimestampNs) / 1e3; }
		}
	}
	double mainSeconds = threadSeconds() - mainStart;
	static Thread threadsAfter[THREADS];
	int threadsAfterCount = threadsOf(threadsAfter);
	measuring = 0;
	running = 0;
	pthread_join(producer, NULL);
	double processTotal = processSeconds() - processStart;
	btrcShimWindowSetDisplayFrameActive(window, false);

	static double gaps[PRESENTED_CAPACITY];
	int gapCount = 0;
	for (int index = 1; index < presentedCount; index++) { gaps[gapCount++] = presented[index] - presented[index - 1]; }
	double median = rank(gaps, gapCount, 0.5);
	const char* configured = getenv("BTRC_FRAMES_HZ");
	double refresh = configured != NULL && atof(configured) > 0.0 ? 1.0 / atof(configured) : refreshNs != 0 ? refreshNs / 1e9 : median > 0.0 ? median : 1.0 / 60.0;
	int dropped = 0;
	for (int index = 0; index < gapCount; index++) {
		if (gaps[index] > refresh * 1.5) { dropped += (int)lround(gaps[index] / refresh) - 1; }
	}
	double refreshes = seconds / refresh;
	double others = processTotal - mainSeconds - producerSeconds;
	printf("toolkit %s mode %s refresh %.2f Hz over %.1f s\n", argv[1], argv[2], 1.0 / refresh, seconds);
	printf("  frames committed %llu (%.0f/s), shown %d (%.1f/s), discarded %llu, no free buffer %llu\n", commits, commits / seconds, presentedCount, presentedCount / seconds, discarded, starved);
	printf("  dropped %d, gaps p50 %.2f p99 %.2f max %.2f ms, display-link events %llu (%.1f/s)\n", dropped, median * 1e3, rank(gaps, gapCount, 0.99) * 1e3, rank(gaps, gapCount, 1.0) * 1e3, frameEvents, frameEvents / seconds);
	if (!uncapped) { printf("  beat to commit p50 %.0f p99 %.0f max %.0f us\n", rank(answered, answeredCount, 0.5), rank(answered, answeredCount, 0.99), rank(answered, answeredCount, 1.0)); }
	printf("  CPU per refresh: main thread %.1f us, toolkit's other threads %.1f us, producer %.1f us\n", mainSeconds / refreshes * 1e6, others / refreshes * 1e6, producerSeconds / refreshes * 1e6);
	if (commits > 0) { printf("  CPU per committed frame: main thread %.2f us, toolkit's other threads %.2f us\n", mainSeconds / (double)commits * 1e6, others / (double)commits * 1e6); }
	printf("  GPU surface wl_surface#%u\n", wl_proxy_get_id((struct wl_proxy*)source.second));
	printf("  threads, us per committed frame:");
	for (int after = 0; after < threadsAfterCount; after++) {
		unsigned long long before = 0;
		for (int index = 0; index < threadsBeforeCount; index++) {
			if (threadsBefore[index].id == threadsAfter[after].id) { before = threadsBefore[index].ran; }
		}
		double used = (double)(threadsAfter[after].ran - before) / 1e3 / (double)(commits > 0 ? commits : 1);
		if (used >= 0.05) { printf(" %s %.2f", threadsAfter[after].name, used); }
	}
	printf("\n");
	btrcShimWindowDestroy(window);
	return 0;
}
