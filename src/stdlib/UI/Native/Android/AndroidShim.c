/* The Android side of the shim provider; ../Shim/Shim.h and ShimControls.h
 * are the contract.
 *
 * The views are Android's, made and owned by dev.btrc.shim.Shim on the
 * activity's UI thread (Java, package dev.btrc.shim). The program runs on a thread
 * of its own: each function here calls one static method of that class and
 * returns when the UI thread has done the work. What a person does comes
 * back as events the Java side pushes onto the queue below, which the
 * program polls; no callback enters BTRC. */
#include "AndroidShimPrivate.h"
#include "JavaText.h"
#include "../Shim/ShimInjectUtil.h"
#include "../Shim/FolderDialogAdapter.h"
#include "../Shim/ShimAccessibility.h"

#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>

static bool btrcAndroidPublish(const BtrcShimEvent* events, unsigned int count, const char* text, bool touch);
static void btrcAndroidFlushPlacement(BtrcShimWindow* window);
static double btrcAndroidDensity(void);
#include "AndroidPixels.generated.h"
#include "AndroidShimPolicy.generated.h"

/* The values Shim.java pushes are this header's. */
_Static_assert(BTRC_SHIM_EVENT_WINDOW_SHOWN == 3 && BTRC_SHIM_EVENT_WINDOW_RESIZED == 6 && BTRC_SHIM_EVENT_WINDOW_PIXEL_SIZE_CHANGED == 7, "Shim.java's window events");
_Static_assert(BTRC_SHIM_EVENT_WINDOW_MOUSE_ENTER == 11 && BTRC_SHIM_EVENT_WINDOW_FOCUS_GAINED == 13 && BTRC_SHIM_EVENT_WINDOW_CLOSE_REQUESTED == 15, "Shim.java's window events");
_Static_assert(BTRC_SHIM_EVENT_KEY_DOWN == 16 && BTRC_SHIM_EVENT_KEY_UP == 17 && BTRC_SHIM_EVENT_TEXT_INPUT == 19 && BTRC_SHIM_EVENT_MOUSE_MOTION == 20 && BTRC_SHIM_EVENT_MOUSE_BUTTON_DOWN == 21 && BTRC_SHIM_EVENT_MOUSE_BUTTON_UP == 22 && BTRC_SHIM_EVENT_MOUSE_WHEEL == 23, "Shim.java's input events");
_Static_assert(BTRC_SHIM_EVENT_CONTROL_ACTIVATED == 24 && BTRC_SHIM_EVENT_CONTROL_SLIDER_PRESSED == 27 && BTRC_SHIM_EVENT_CONTROL_SELECT_OPENED == 31, "Shim.java's control events");
_Static_assert(BTRC_SHIM_EVENT_CONTROL_TEXT_CHANGED == 35 && BTRC_SHIM_EVENT_CONTROL_SCROLLBAR_CHANGED == 38 && BTRC_SHIM_EVENT_CONTROL_WEB_NAVIGATION == 40, "Shim.java's control events");
_Static_assert(BTRC_SHIM_EVENT_DISPLAY_FRAME == 46, "Shim.java's display-frame event");
_Static_assert(BTRC_SHIM_EVENT_WINDOW_LIVE_RESIZE_START == 47 && BTRC_SHIM_EVENT_WINDOW_LIVE_RESIZE_END == 48, "Shim.java's live-resize events");
_Static_assert(BTRC_SHIM_EVENT_TEXT_EDITING == 18 && BTRC_SHIM_EVENT_ACCESSIBILITY_ACTION == 51 && BTRC_SHIM_EVENT_TEXT_COMMAND == 52, "ShimDrawn.java's events");
_Static_assert(BTRC_SHIM_KEY_ESCAPE == 1 && BTRC_SHIM_KEY_RETURN == 2 && BTRC_SHIM_KEY_SPACE == 4 && BTRC_SHIM_KEY_TAB == 9 && BTRC_SHIM_KEY_END == 13 && BTRC_SHIM_KEY_V == 20, "Shim.java's keys");
_Static_assert(BTRC_SHIM_KEY_PAGE_UP == 21 && BTRC_SHIM_KEY_PAGE_DOWN == 22, "Shim.java's page keys");
_Static_assert(BTRC_SHIM_KEY_F10 == 23 && BTRC_SHIM_KEY_MENU == 24, "Shim.java's context keys");
_Static_assert(BTRC_SHIM_TOUCH_BEGAN == 0 && BTRC_SHIM_TOUCH_MOVED == 1 && BTRC_SHIM_TOUCH_STATIONARY == 2 &&
               BTRC_SHIM_TOUCH_ENDED == 3 && BTRC_SHIM_TOUCH_CANCELLED == 4, "Shim.java's touch phases");
_Static_assert(BTRC_SHIM_MOD_SHIFT == 1 && BTRC_SHIM_MOD_CTRL == 2 && BTRC_SHIM_MOD_ALT == 4, "Shim.java's modifiers");
_Static_assert(BTRC_SHIM_CURSOR_NONE == 13, "Shim.java's cursors");
_Static_assert(BTRC_SHIM_EVENT_WINDOW_MODE_CHANGED == 49 && BTRC_SHIM_EVENT_POINTER_MOTION_RELATIVE == 50, "Shim.java's mode events");
_Static_assert(BTRC_SHIM_WINDOW_MODE_FULL_SCREEN == 0 && BTRC_SHIM_WINDOW_MODE_POINTER_LOCK == 1, "ShimModes.java's modes");
_Static_assert(BTRC_SHIM_WINDOW_MODE_REQUESTED == 0 && BTRC_SHIM_WINDOW_MODE_USER == 1 && BTRC_SHIM_WINDOW_MODE_FOCUS_LOST == 2 && BTRC_SHIM_WINDOW_MODE_REFUSED == 3, "ShimModes.java's reasons");

static bool shimEventAllowed(const void* source, unsigned int index);
static void shimWriteEvent(unsigned int slot, const void* source, unsigned int index, bool stamp);
static void shimReadEvent(unsigned int slot, void* output, const char* text);
static unsigned int shimEventType(unsigned int slot);
static unsigned int shimEventWindow(unsigned int slot);
static void shimShiftEvent(unsigned int from, unsigned int to);
#include "../Shim/ShimEventQueuePolicy.generated.h"

static struct {
	BtrcShimEvent events[SHIM_QUEUE_CAPACITY];
	ShimEventQueue queue;
	pthread_mutex_t lock;
	pthread_cond_t arrived;
	bool (*accept)(const BtrcShimEvent* event);
	unsigned long serial;
} btrcAndroidQueue = {.lock = PTHREAD_MUTEX_INITIALIZER, .arrived = PTHREAD_COND_INITIALIZER};

static JavaVM* btrcAndroidMachine;
static jclass btrcAndroidShim;
static jclass btrcAndroidDrawn;
static jclass btrcAndroidViews;
static pthread_t btrcAndroidThread;
static bool btrcAndroidStarted;
static BtrcShimWindow** androidWindows(void) {
	static BtrcShimWindow* windows;
	return &windows;
}
static char btrcAndroidFailure[160];
static BtrcShimLiveResizeFn btrcAndroidLiveResize;

void btrcAndroidFail(const char* message) { snprintf(btrcAndroidFailure, sizeof btrcAndroidFailure, "%s", message); }

const char* btrcShimError(void) { return btrcAndroidFailure; }

JNIEnv* btrcAndroidEnv(void) {
	JNIEnv* env = NULL;
	if (btrcAndroidMachine == NULL) { return NULL; }
	if ((*btrcAndroidMachine)->GetEnv(btrcAndroidMachine, (void**)&env, JNI_VERSION_1_6) == JNI_OK) { return env; }
	/* The program's thread stays attached for its life. */
	return (*btrcAndroidMachine)->AttachCurrentThread(btrcAndroidMachine, &env, NULL) == JNI_OK ? env : NULL;
}

jclass btrcAndroidShimClass(void) { return btrcAndroidShim; }

jclass btrcAndroidDrawnClass(void) { return btrcAndroidDrawn; }
jclass btrcAndroidViewsClass(void) { return btrcAndroidViews; }

/* A static method of Shim, looked up once per call site. A missing one is a
 * build that does not match its Java: nothing can be done but say so. */
jmethodID btrcAndroidMethod(JNIEnv* env, jclass class, const char* name, const char* signature) {
	jmethodID method = (*env)->GetStaticMethodID(env, class, name, signature);
	if (method == NULL) {
		(*env)->ExceptionClear(env);
		fprintf(stderr, "btrc: dev.btrc.shim has no %s%s\n", name, signature);
		abort();
	}
	return method;
}

jstring btrcAndroidString(JNIEnv* env, const char* text) {
	size_t count = 0;
	uint16_t* units = btrcJavaUtf16(text == NULL ? "" : text, &count);
	if (units == NULL || count > INT32_MAX) { free(units); return NULL; }
	jstring result = (*env)->NewString(env, (const jchar*)units, (jsize)count);
	free(units);
	return result;
}

char* btrcAndroidText(JNIEnv* env, jstring text) {
	if (text == NULL) { return NULL; }
	jsize count = (*env)->GetStringLength(env, text);
	const jchar* units = (*env)->GetStringChars(env, text, NULL);
	if (units == NULL) { return NULL; }
	char* result = btrcJavaUtf8((const uint16_t*)units, count < 0 ? 0u : (size_t)count);
	(*env)->ReleaseStringChars(env, text, units);
	return result;
}

/* A Java exception in a shim call is a defect of the shim: report it and
 * carry on with the call's zero result. */
bool btrcAndroidFailed(JNIEnv* env) {
	if (!(*env)->ExceptionCheck(env)) { return false; }
	(*env)->ExceptionDescribe(env);
	(*env)->ExceptionClear(env);
	return true;
}

/* When linked, Library.Java owns the application VM for non-UI providers. */
extern int btrcJavaAdopt(JavaVM*) __attribute__((weak));

jint JNI_OnLoad(JavaVM* machine, void* reserved) {
	(void)reserved;
	JNIEnv* env = NULL;
	btrcAndroidMachine = machine;
	if (btrcJavaAdopt && btrcJavaAdopt(machine) != JNI_OK) { return JNI_ERR; }
	if ((*machine)->GetEnv(machine, (void**)&env, JNI_VERSION_1_6) != JNI_OK) { return JNI_ERR; }
	/* The application's own classes are found from this thread, which loaded the library. */
	jclass shim = (*env)->FindClass(env, "dev/btrc/shim/Shim");
	if (shim == NULL) { (*env)->ExceptionClear(env); return JNI_VERSION_1_6; }
	btrcAndroidShim = (*env)->NewGlobalRef(env, shim);
	jclass drawn = (*env)->FindClass(env, "dev/btrc/shim/ShimDrawn");
	if (drawn == NULL) { (*env)->ExceptionClear(env); } else { btrcAndroidDrawn = (*env)->NewGlobalRef(env, drawn); }
	jclass views = (*env)->FindClass(env, "dev/btrc/shim/ShimViews");
	if (views == NULL) { (*env)->ExceptionClear(env); } else { btrcAndroidViews = (*env)->NewGlobalRef(env, views); }
	return JNI_VERSION_1_6;
}

static bool shimEventAllowed(const void* source, unsigned int index) {
	return !btrcAndroidQueue.accept || btrcAndroidQueue.accept((const BtrcShimEvent*)source + index);
}

static void shimWriteEvent(unsigned int slot, const void* source, unsigned int index, bool stamp) {
	BtrcShimEvent* event = &btrcAndroidQueue.events[slot];
	*event = ((const BtrcShimEvent*)source)[index];
	if (stamp && !event->timestampNs) { event->timestampNs = btrcShimTicksNS(); }
	event->text = NULL;
}

static void shimReadEvent(unsigned int slot, void* output, const char* text) {
	BtrcShimEvent* event = output;
	*event = btrcAndroidQueue.events[slot];
	event->text = text;
}

static unsigned int shimEventType(unsigned int slot) { return btrcAndroidQueue.events[slot].type; }
static unsigned int shimEventWindow(unsigned int slot) { return btrcAndroidQueue.events[slot].window; }
static void shimShiftEvent(unsigned int from, unsigned int to) { btrcAndroidQueue.events[to] = btrcAndroidQueue.events[from]; }

static bool btrcAndroidPublish(const BtrcShimEvent* events, unsigned int count, const char* text, bool touch) {
	pthread_mutex_lock(&btrcAndroidQueue.lock);
	bool queued = shimEnqueue(&btrcAndroidQueue.queue, events, count, text, touch);
	if (queued || !touch) {
		btrcAndroidQueue.serial++;
		pthread_cond_broadcast(&btrcAndroidQueue.arrived);
	}
	pthread_mutex_unlock(&btrcAndroidQueue.lock);
	return queued;
}

bool btrcAndroidPush(const BtrcShimEvent* event, const char* text) {
	return btrcAndroidPublish(event, 1u, text, false);
}

int btrcAndroidQueued(unsigned int firstType, unsigned int lastType) {
	pthread_mutex_lock(&btrcAndroidQueue.lock);
	int found = shimQueued(&btrcAndroidQueue.queue, firstType, lastType);
	pthread_mutex_unlock(&btrcAndroidQueue.lock);
	return found;
}

void btrcAndroidQueueFlush(void) {
	pthread_mutex_lock(&btrcAndroidQueue.lock);
	shimDiscard(&btrcAndroidQueue.queue, true, 0u, BTRC_SHIM_EVENT_USER);
	pthread_mutex_unlock(&btrcAndroidQueue.lock);
}

void btrcAndroidQueueFilter(bool (*accept)(const BtrcShimEvent* event)) {
	pthread_mutex_lock(&btrcAndroidQueue.lock);
	btrcAndroidQueue.accept = accept;
	pthread_mutex_unlock(&btrcAndroidQueue.lock);
}

/* Demand-driven Choreographer display-frame event from Android UI thread. */
JNIEXPORT void JNICALL Java_dev_btrc_shim_Shim_pushDisplayFrame(JNIEnv* env, jclass type, jint window,
        jlong timestampNs, jlong targetTimestampNs, jint refreshRateMillihertz, jdouble displayScale, jlong sequence) {
    (void)env;
    (void)type;
    androidDisplayFrame(window, timestampNs, targetTimestampNs, refreshRateMillihertz, displayScale, sequence);
}

/* Keep every contact of one native frame together. MotionEvent pointer ids span 0..31. */
JNIEXPORT void JNICALL Java_dev_btrc_shim_Shim_pushTouches(JNIEnv* env, jclass type, jint window,
        jintArray contacts, jfloatArray positions, jfloat width, jfloat height,
        jint modifiers, jdouble timestamp, jboolean indirect) {
    (void)type;
    jsize fields = (*env)->GetArrayLength(env, contacts);
    int count = androidContactCount(fields, (*env)->GetArrayLength(env, positions), width, height);
    if (!count) return;
    jint ids[ANDROID_MAX_CONTACTS * 3];
    jfloat xy[ANDROID_MAX_CONTACTS * 2];
    (*env)->GetIntArrayRegion(env, contacts, 0, fields, ids);
    (*env)->GetFloatArrayRegion(env, positions, 0, count * 2, xy);
    if ((*env)->ExceptionCheck(env)) return;
    androidTouchFrame(window, ids, xy, count, width, height, modifiers, timestamp, indirect != JNI_FALSE);
}

/* Shim.push: what a person did, from the UI thread or the web engine's. */
JNIEXPORT void JNICALL Java_dev_btrc_shim_Shim_push(JNIEnv* env, jclass class, jint type, jint window, jint control, jfloat x, jfloat y, jfloat wheelX, jfloat wheelY, jint button, jint clicks, jint scancode, jint key, jint modifiers, jint data1, jint data2, jint down, jdouble value, jstring text) {
	(void)class;
	char* characters = btrcAndroidText(env, text);
	androidInput(type, window, control, x, y, wheelX, wheelY, button, clicks, scancode,
		key, modifiers, data1, data2, down, value, characters);
	free(characters);
}

/* Points one of the program's standard streams at a file, in one step. The
 * activity's other threads open descriptors of their own meanwhile, and
 * freopen closes the stream's descriptor before it takes the number again:
 * a render thread's descriptor could be given that number in between, and
 * the program's output was lost when that thread closed it. */
static bool btrcAndroidRedirect(FILE* stream, int descriptor, const char* path) {
	int file = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0666);
	if (file < 0) { return false; }
	fflush(stream);
	bool moved = dup2(file, descriptor) == descriptor;
	close(file);
	return moved;
}

/* The program's main, on the thread the activity made for it. Its standard
 * output and error go to files in the application's own directory, where a
 * test host reads them, with its result beside them when it ends. */
extern int main(int count, char** arguments);

static int androidRunMain(int argc, char** argv) { return main(argc, argv); }

static char* androidReadArgument(void* opaque, void* arguments, int index) {
	JNIEnv* env = opaque;
	jstring item = (*env)->GetObjectArrayElement(env, (jobjectArray)arguments, (jsize)index);
	char* text = btrcAndroidText(env, item);
	(*env)->DeleteLocalRef(env, item);
	return text;
}

extern int btrcAudioAndroidInstall(JavaVM*, jobject) __attribute__((weak));

JNIEXPORT jint JNICALL Java_dev_btrc_shim_ShimActivity_nativeMain(JNIEnv* env, jobject activity, jstring directory, jobjectArray arguments) {
	if (btrcAudioAndroidInstall && btrcAudioAndroidInstall(btrcAndroidMachine, activity) != 0) { return 127; }
	char* home = btrcAndroidText(env, directory);
	if (home == NULL) { return 127; }
	if (chdir(home) != 0 || setenv("HOME", home, 1) != 0 || setenv("TMPDIR", home, 0) != 0 ||
			!btrcAndroidRedirect(stdout, STDOUT_FILENO, "stdout.txt") ||
			!btrcAndroidRedirect(stderr, STDERR_FILENO, "stderr.txt")) {
		free(home);
		return 127;
	}
	/* The program can change directory before it returns. */
	int directoryFd = open(".", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	free(home);
	int result = androidStartProgram(env, arguments, (*env)->GetArrayLength(env, arguments));
	fflush(stdout);
	fflush(stderr);
	if (directoryFd >= 0) {
		int status = openat(directoryFd, "exit.txt", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0666);
		if (status >= 0) { dprintf(status, "%d\n", result); close(status); }
		close(directoryFd);
	}
	return result;
}

bool btrcShimInit(void) {
	if (btrcAndroidStarted) { return pthread_equal(btrcAndroidThread, pthread_self()) != 0; }
	if (btrcAndroidEnv() == NULL || btrcAndroidShim == NULL) { btrcAndroidFail("the program is not running in an activity of dev.btrc.shim"); return false; }
	btrcAndroidThread = pthread_self();
	btrcAndroidStarted = true;
	return true;
}

bool btrcShimIsMainThread(void) { return !btrcAndroidStarted || pthread_equal(btrcAndroidThread, pthread_self()) != 0; }

unsigned long long btrcShimTicksNS(void) {
	struct timespec now;
	clock_gettime(CLOCK_MONOTONIC, &now);
	return (unsigned long long)now.tv_sec * 1000000000ULL + (unsigned long long)now.tv_nsec;
}

#define BTRC_ANDROID_CALL(env, name, signature) \
	static jmethodID method; \
	JNIEnv* env = btrcAndroidEnv(); \
	if (method == NULL) { method = btrcAndroidMethod(env, btrcAndroidShim, name, signature); } \
	(*env)->PushLocalFrame(env, 16)

#define BTRC_ANDROID_DONE(env) \
	btrcAndroidFailed(env); \
	(*env)->PopLocalFrame(env, NULL)

void btrcShimSetLiveResizeCallback(BtrcShimLiveResizeFn callback) {
	btrcAndroidLiveResize = callback;
}

/* Controls made from now on take the appearance's theme. */
void btrcShimSetDarkAppearance(bool dark) {
	if (btrcAndroidEnv() == NULL || btrcAndroidShim == NULL) { return; }
	BTRC_ANDROID_CALL(env, "setDark", "(Z)V");
	(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jboolean)dark);
	BTRC_ANDROID_DONE(env);
}

static bool androidAttached(void) { return btrcAndroidShim != NULL; }

/* A typed JNI adapter owns the cached method for one static Java call. */
#define BTRC_ANDROID_VOID(name, signature, ...) \
	if (!btrcAndroidShim) { return; } \
	BTRC_ANDROID_CALL(env, name, signature); \
	(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, __VA_ARGS__); \
	BTRC_ANDROID_DONE(env)

#define BTRC_ANDROID_RESULT(type, call, name, signature, ...) \
	if (!btrcAndroidShim) { return 0; } \
	BTRC_ANDROID_CALL(env, name, signature); \
	type result = (*env)->call(env, btrcAndroidShim, method, __VA_ARGS__); \
	if (btrcAndroidFailed(env)) { result = 0; } \
	(*env)->PopLocalFrame(env, NULL); \
	return result

static void androidAppearance(int id, int appearance) {
	if (!btrcAndroidEnv()) { return; }
	BTRC_ANDROID_VOID("windowSetAppearance", "(II)V", (jint)id, (jint)appearance);
}

static double btrcAndroidDensity(void) {
	static double density;
	if (density <= 0.0) {
		BTRC_ANDROID_CALL(env, "windowDensity", "()F");
		density = (double)(*env)->CallStaticFloatMethod(env, btrcAndroidShim, method);
		BTRC_ANDROID_DONE(env);
		if (!(density > 0.0)) { density = 1.0; }
	}
	return density;
}

static int androidWindowCreate(const char* title) {
	BTRC_ANDROID_RESULT(jint, CallStaticIntMethod, "windowCreate", "(Ljava/lang/String;)I", btrcAndroidString(env, title));
}

static void androidWindowDestroy(int id) {
	BTRC_ANDROID_VOID("windowDestroy", "(I)V", (jint)id);
}

static void androidWindowShow(int id) {
	BTRC_ANDROID_VOID("windowShow", "(I)V", (jint)id);
}

static void androidPresentSheet(int id, int parent, int width, int height) {
	BTRC_ANDROID_VOID("windowPresentSheet", "(IIII)V", (jint)id, (jint)parent, (jint)width, (jint)height);
}

static void androidWindowHide(int id) {
	BTRC_ANDROID_VOID("windowHide", "(I)V", (jint)id);
}

static bool androidWindowShown(int id) {
	BTRC_ANDROID_RESULT(jboolean, CallStaticBooleanMethod, "windowIsShown", "(I)Z", (jint)id);
}

bool btrcShimWindowIsMinimized(BtrcShimWindow* window) { (void)window; return false; }

static void androidTitle(int id, const char* title) {
	BTRC_ANDROID_VOID("windowSetTitle", "(ILjava/lang/String;)V", (jint)id, btrcAndroidString(env, title));
}

void btrcShimWindowSetMinimumSize(BtrcShimWindow* window, int width, int height) {
	(void)window;
	(void)width;
	(void)height;
}

static void androidReadPixelSize(BtrcShimWindow* window, int* size) {
	BTRC_ANDROID_CALL(env, "windowPixelSize", "(I)[I");
	jintArray values = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)window->id);
	if (!btrcAndroidFailed(env) && values != NULL) { (*env)->GetIntArrayRegion(env, values, 0, 2, size); }
	BTRC_ANDROID_DONE(env);
}

double btrcShimWindowPixelDensity(BtrcShimWindow* window) { (void)window; return btrcAndroidDensity(); }

static int androidDisplayRate(int id) {
	BTRC_ANDROID_RESULT(jint, CallStaticIntMethod, "windowRefreshRateMillihertz", "(I)I", (jint)id);
}

static long long androidDisplayId(int id) {
	BTRC_ANDROID_RESULT(jlong, CallStaticLongMethod, "windowDisplayId", "(I)J", (jint)id);
}

void btrcShimWindowSafeAreaInsets(BtrcShimWindow* window, double* top, double* bottom, double* left, double* right) {
	jfloat raw[4];
	bool valid = false;
	if (btrcAndroidShim && window) {
		BTRC_ANDROID_CALL(env, "windowSafeAreaInsets", "(I)[F");
		jfloatArray arr = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)window->id);
		if (!btrcAndroidFailed(env) && arr != NULL) {
			(*env)->GetFloatArrayRegion(env, arr, 0, 4, raw);
			valid = !btrcAndroidFailed(env);
		}
		BTRC_ANDROID_DONE(env);
	}
	androidInsets(valid ? raw : NULL, top, bottom, left, right);
}

int btrcShimInputModality(void) {
	if (!btrcAndroidShim) { return 1; }
	BTRC_ANDROID_CALL(env, "inputModality", "()I");
	jint mode = (*env)->CallStaticIntMethod(env, btrcAndroidShim, method);
	BTRC_ANDROID_DONE(env);
	return (int)mode;
}

static void androidDisplayFrameActive(int id, bool active) {
	BTRC_ANDROID_VOID("windowSetDisplayFrameActive", "(IZ)V", (jint)id, (jboolean)active);
}

static void androidSetCursor(int id, int cursor) {
	BTRC_ANDROID_VOID("windowSetCursor", "(II)V", (jint)id, (jint)cursor);
}

/* The Java side resamples the picture to the display's density. A picture
 * it cannot take leaves the cursor as it was. */
bool btrcShimWindowSetPixelCursor(BtrcShimWindow* window, const unsigned char* rgba, int width, int height, int hotX, int hotY, double scale) {
	if (!btrcAndroidShim || !window) { return false; }
	jsize bytes = androidCursorBytes(width, height, scale);
	if (rgba != NULL && !bytes) { return false; }
	BTRC_ANDROID_CALL(env, "windowSetPixelCursor", "(I[BIIIID)Z");
	jbyteArray pixels = NULL;
	bool set = false;
	if (rgba != NULL) {
		pixels = (*env)->NewByteArray(env, bytes);
		if (pixels != NULL) { (*env)->SetByteArrayRegion(env, pixels, 0, bytes, (const jbyte*)rgba); }
	}
	if (rgba == NULL || pixels != NULL) {
		set = (*env)->CallStaticBooleanMethod(env, btrcAndroidShim, method, (jint)window->id, pixels, (jint)width, (jint)height, (jint)hotX, (jint)hotY, (jdouble)scale) != JNI_FALSE;
	}
	BTRC_ANDROID_DONE(env);
	return set;
}

static void androidRequestMode(int id, int mode, bool on) {
	BTRC_ANDROID_VOID("windowRequestMode", "(IIZ)V", (jint)id, (jint)mode, (jboolean)on);
}

static bool androidModeActive(int id, int mode) {
	BTRC_ANDROID_RESULT(jboolean, CallStaticBooleanMethod, "windowModeActive", "(II)Z", (jint)id, (jint)mode);
}

int btrcShimWindowConfirm(BtrcShimWindow* window, const char* title, const char* message, const char* packedButtons, int count) {
	(void)window;
	if (!btrcAndroidShim) { return -1; }
	BTRC_ANDROID_CALL(env, "windowConfirm", "(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;I)I");
	jint chosen = (*env)->CallStaticIntMethod(env, btrcAndroidShim, method,
		btrcAndroidString(env, title), btrcAndroidString(env, message),
		btrcAndroidString(env, packedButtons), (jint)count);
	BTRC_ANDROID_DONE(env);
	return (int)chosen;
}

char* btrcShimWindowPrompt(BtrcShimWindow* window, const char* title, const char* message, const char* defaultValue, const char* placeholder, const char* confirmLabel, const char* cancelLabel) {
	(void)window;
	if (!btrcAndroidShim) { return NULL; }
	char* result = NULL;
	BTRC_ANDROID_CALL(env, "windowPrompt", "(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;");
	jstring entered = (jstring)(*env)->CallStaticObjectMethod(
		env, btrcAndroidShim, method,
		btrcAndroidString(env, title),
		btrcAndroidString(env, message),
		btrcAndroidString(env, defaultValue),
		btrcAndroidString(env, placeholder),
		btrcAndroidString(env, androidLabel(confirmLabel, "OK")),
		btrcAndroidString(env, androidLabel(cancelLabel, "Cancel"))
	);
	if (!btrcAndroidFailed(env) && entered != NULL) {
		result = btrcAndroidText(env, entered);
	}
	BTRC_ANDROID_DONE(env);
	return result;
}

static void androidSetDynamicRange(int id, bool enabled) {
	BTRC_ANDROID_VOID("windowSetExtendedDynamicRange", "(IZ)V", (jint)id, (jboolean)enabled);
}

static void androidSetColorSpace(int id, int colorSpace) {
	BTRC_ANDROID_VOID("windowSetColorSpace", "(II)V", (jint)id, (jint)colorSpace);
}

static double androidCurrentHeadroom(int id) {
	BTRC_ANDROID_RESULT(jdouble, CallStaticDoubleMethod, "windowCurrentEdrHeadroom", "(I)D", (jint)id);
}

static double androidPotentialHeadroom(int id) {
	BTRC_ANDROID_RESULT(jdouble, CallStaticDoubleMethod, "windowPotentialEdrHeadroom", "(I)D", (jint)id);
}

void btrcShimWindowShowMessage(BtrcShimWindow* window, const char* title, const char* message) {
	(void)window;
	BTRC_ANDROID_VOID("windowShowMessage", "(Ljava/lang/String;Ljava/lang/String;)V", btrcAndroidString(env, title), btrcAndroidString(env, message));
}

/* Frames are presented on the window's surface, never as pictures. */
bool btrcShimWindowSupportsSoftware(BtrcShimWindow* window) { (void)window; return false; }

bool btrcShimWindowShowsPictures(BtrcShimWindow* window) { (void)window; return false; }

void btrcShimWindowShowPicture(BtrcShimWindow* window, const unsigned char* pixels, int pixelWidth, int pixelHeight) {
	(void)window;
	(void)pixels;
	(void)pixelWidth;
	(void)pixelHeight;
}

unsigned int btrcShimModState(void) {
    if (!btrcAndroidShim) return 0;
    BTRC_ANDROID_CALL(env, "modState", "()I");
    jint state = (*env)->CallStaticIntMethod(env, btrcAndroidShim, method);
    BTRC_ANDROID_DONE(env);
    return (unsigned int)state;
}

bool btrcShimSetClipboardText(const char* text) {
	if (text == NULL) { return false; }
	BTRC_ANDROID_CALL(env, "clipboardSet", "(Ljava/lang/String;)Z");
	bool set = (*env)->CallStaticBooleanMethod(env, btrcAndroidShim, method, btrcAndroidString(env, text)) != JNI_FALSE;
	BTRC_ANDROID_DONE(env);
	return set;
}

char* btrcShimGetClipboardText(void) {
	char* copy = NULL;
	BTRC_ANDROID_CALL(env, "clipboardGet", "()Ljava/lang/String;");
	jstring text = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method);
	if (!btrcAndroidFailed(env) && text != NULL) {
		copy = btrcAndroidText(env, text);
	}
	BTRC_ANDROID_DONE(env);
	return copy;
}

bool btrcShimHasClipboardText(void) {
	BTRC_ANDROID_CALL(env, "clipboardHasText", "()Z");
	bool has = (*env)->CallStaticBooleanMethod(env, btrcAndroidShim, method) != JNI_FALSE;
	BTRC_ANDROID_DONE(env);
	return has;
}

void btrcShimFree(char* text) { free(text); }

/* The system draws the line as coverage; the picture is that coverage as white's alpha. */
unsigned char* btrcShimRasterizeText(const char* text, double pixelSize, bool bold, int lineHeight, int* width, int* height) {
	if (text == NULL || width == NULL || height == NULL || pixelSize <= 0.0) { btrcAndroidFail("invalid text run"); return NULL; }
	unsigned char* pixels = NULL;
	BTRC_ANDROID_CALL(env, "rasterizeText", "(Ljava/lang/String;FZI)[B");
	jbyteArray drawn = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, btrcAndroidString(env, text), (jfloat)pixelSize, (jboolean)bold, (jint)lineHeight);
	if (!btrcAndroidFailed(env) && drawn != NULL) {
		jsize length = (*env)->GetArrayLength(env, drawn);
		jbyte* bytes = (*env)->GetByteArrayElements(env, drawn, NULL);
		if (bytes != NULL) {
			pixels = androidTextMask((const unsigned char*)bytes, length, width, height);
			(*env)->ReleaseByteArrayElements(env, drawn, bytes, JNI_ABORT);
		}
	}
	BTRC_ANDROID_DONE(env);
	if (pixels == NULL) { btrcAndroidFail("the text run cannot be drawn"); }
	return pixels;
}

void btrcShimFreePixels(unsigned char* pixels) { free(pixels); }

static unsigned long long androidWallTime(void) {
	struct timespec now;
	clock_gettime(CLOCK_REALTIME, &now);
	return (unsigned long long)now.tv_sec * 1000000000ULL + (unsigned long long)now.tv_nsec;
}

static bool androidWaitUntil(unsigned long long deadline) {
	if (!deadline) { return pthread_cond_wait(&btrcAndroidQueue.arrived, &btrcAndroidQueue.lock) == 0; }
	struct timespec until = {(time_t)(deadline / 1000000000ULL), (long)(deadline % 1000000000ULL)};
	return pthread_cond_timedwait(&btrcAndroidQueue.arrived, &btrcAndroidQueue.lock, &until) == 0;
}

int btrcShimWaitEvent(BtrcShimEvent* out, int timeoutMilliseconds) {
	btrcAndroidViewsFlush();
	pthread_mutex_lock(&btrcAndroidQueue.lock);
	androidWaitForEvent(&btrcAndroidQueue.queue.count, timeoutMilliseconds);
	int popped = shimDequeue(&btrcAndroidQueue.queue, out);
	pthread_mutex_unlock(&btrcAndroidQueue.lock);
	return popped;
}

int btrcShimPollEvent(BtrcShimEvent* out) { return btrcShimWaitEvent(out, 0); }

/* Android brings an activity forward only at the person's request. */
bool btrcShimApplicationActivate(void) { return false; }

BtrcShimFileDialog* btrcShimFileDialogOpen(BtrcShimWindow* window, int mode, const char* title, const char* initialDirectory, const char* defaultName, const char* filters, bool canCreateDirectories) {
	(void)window;
	(void)initialDirectory;
	(void)defaultName;
	(void)canCreateDirectories;
	JNIEnv* env = btrcAndroidEnv();
	if (env == NULL || btrcAndroidShim == NULL) {
		btrcAndroidFail("Android UI is not attached");
		return NULL;
	}
	jmethodID method = btrcAndroidMethod(env, btrcAndroidShim, "openFileDialog", "(ILjava/lang/String;Ljava/lang/String;)I");
	jstring jTitle = btrcAndroidString(env, title);
	jstring jFilters = btrcAndroidString(env, filters);
	jint id = (*env)->CallStaticIntMethod(env, btrcAndroidShim, method, (jint)mode, jTitle, jFilters);
	(*env)->DeleteLocalRef(env, jTitle);
	(*env)->DeleteLocalRef(env, jFilters);
	if (btrcAndroidFailed(env) || id <= 0) {
		btrcAndroidFail("Android file picker failed to open");
		return NULL;
	}
	return androidCreateDialog(id);
}

static void btrcAndroidCopyFileDialogError(JNIEnv* env, int id) {
	jmethodID method = btrcAndroidMethod(env, btrcAndroidShim, "fileDialogError", "(I)Ljava/lang/String;");
	jstring err = (jstring)(*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)id);
	if (!btrcAndroidFailed(env) && err != NULL) {
		char* utf = btrcAndroidText(env, err);
		if (utf != NULL && utf[0] != '\0') { btrcAndroidFail(utf); }
		free(utf);
		(*env)->DeleteLocalRef(env, err);
	}
}

static char* androidReadPath(void* opaque, void* method, int id, int index) {
	JNIEnv* env = opaque;
	jstring value = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, (jmethodID)method, (jint)id, (jint)index);
	if (btrcAndroidFailed(env) || value == NULL) { return NULL; }
	char* utf = btrcAndroidText(env, value);
	(*env)->DeleteLocalRef(env, value);
	return utf;
}

static void btrcAndroidLoadFileDialogPaths(JNIEnv* env, BtrcShimFileDialog* dialog) {
	if (dialog->pathsLoaded) { return; }
	jmethodID countMethod = btrcAndroidMethod(env, btrcAndroidShim, "fileDialogPathCount", "(I)I");
	jint count = (*env)->CallStaticIntMethod(env, btrcAndroidShim, countMethod, (jint)dialog->id);
	if (btrcAndroidFailed(env)) { return; }
	jmethodID atMethod = btrcAndroidMethod(env, btrcAndroidShim, "fileDialogPathAt", "(II)Ljava/lang/String;");
	if (atMethod != NULL) { androidLoadPaths(dialog, env, atMethod, count); }
}

int btrcShimFileDialogState(BtrcShimFileDialog* dialog) {
	if (dialog == NULL) { return 3; }
	JNIEnv* env = btrcAndroidEnv();
	if (env == NULL || btrcAndroidShim == NULL) { return 3; }
	jmethodID method = btrcAndroidMethod(env, btrcAndroidShim, "fileDialogState", "(I)I");
	jint state = (*env)->CallStaticIntMethod(env, btrcAndroidShim, method, (jint)dialog->id);
	if (btrcAndroidFailed(env)) { return 3; }
	if (state == 1) { btrcAndroidLoadFileDialogPaths(env, dialog); }
	else if (state == 3 || state == 4) { btrcAndroidCopyFileDialogError(env, dialog->id); }
	return (int)state;
}

int btrcShimFileDialogPathCount(const BtrcShimFileDialog* dialog) { return dialog == NULL ? 0 : dialog->pathCount; }

const char* btrcShimFileDialogPathAt(const BtrcShimFileDialog* dialog, int index) {
	return androidDialogPath(dialog, index);
}

void btrcShimFileDialogRelease(BtrcShimFileDialog* dialog) {
	if (dialog == NULL) { return; }
	JNIEnv* env = btrcAndroidEnv();
	if (env != NULL && btrcAndroidShim != NULL && dialog->id > 0) {
		jmethodID method = btrcAndroidMethod(env, btrcAndroidShim, "fileDialogRelease", "(I)V");
		(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jint)dialog->id);
		btrcAndroidFailed(env);
	}
	androidFreeDialog(dialog);
}

int btrcShimAutomationDisplay(void) { return BTRC_SHIM_DISPLAY_ANDROID; }

int btrcShimTouchCapability(void) { return BTRC_SHIM_TOUCH_SUPPORTS_DIRECT | BTRC_SHIM_TOUCH_SUPPORTS_INDIRECT; }
const char* btrcShimTouchLimitation(void) { return ""; }

unsigned long btrcShimAutomationSerial(void) {
	pthread_mutex_lock(&btrcAndroidQueue.lock);
	unsigned long serial = btrcAndroidQueue.serial;
	pthread_mutex_unlock(&btrcAndroidQueue.lock);
	return serial;
}

/* Wait until something arrives after `serial` and arrivals then pause, or the timeout passes. */
int btrcShimAutomationAwait(unsigned long serial, int timeoutMilliseconds) {
	pthread_mutex_lock(&btrcAndroidQueue.lock);
	int arrived = androidAwaitInput(&btrcAndroidQueue.serial, serial, timeoutMilliseconds);
	pthread_mutex_unlock(&btrcAndroidQueue.lock);
	return arrived;
}

int btrcShimAutomationPointer(unsigned int window, double* x, double* y) {
	int inside = 0;
	BTRC_ANDROID_CALL(env, "windowPointer", "(I)[F");
	jfloatArray where = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)window);
	if (!btrcAndroidFailed(env) && where != NULL) {
		jfloat values[3] = {0.0f, 0.0f, 0.0f};
		(*env)->GetFloatArrayRegion(env, where, 0, 3, values);
		inside = values[0] != 0.0f ? 1 : 0;
		*x = values[1];
		*y = values[2];
	}
	BTRC_ANDROID_DONE(env);
	return inside;
}

int btrcShimAutomationTextFocused(unsigned int window) {
	BTRC_ANDROID_CALL(env, "windowTextFocused", "(I)Z");
	int focused = (*env)->CallStaticBooleanMethod(env, btrcAndroidShim, method, (jint)window) != JNI_FALSE ? 1 : 0;
	BTRC_ANDROID_DONE(env);
	return focused;
}

/* Controls (ShimControls.h). */

static int androidCreateControl(int kind, unsigned int id, const char* text, const char* more, bool flag) {
	BTRC_ANDROID_CALL(env, "controlCreate", "(IILjava/lang/String;Ljava/lang/String;Z)I");
	jint handle = (*env)->CallStaticIntMethod(env, btrcAndroidShim, method, (jint)kind, (jint)id, btrcAndroidString(env, text), btrcAndroidString(env, more), (jboolean)flag);
	if (btrcAndroidFailed(env)) { handle = 0; }
	BTRC_ANDROID_DONE(env);
	return handle;
}

static void androidDestroyControl(BtrcShimControl* control) {
	if (btrcAndroidShim) {
		BTRC_ANDROID_CALL(env, "controlDestroy", "(I)V");
		(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jint)control->handle);
		BTRC_ANDROID_DONE(env);
	}
	if (control->release) { control->release(control->extension); }
}

/* One call of the shape (handle, text), (handle, flag) or (handle, numbers). */
static void btrcAndroidSetText(const char* name, jmethodID* method, BtrcShimControl* control, const char* text) {
	JNIEnv* env = btrcAndroidEnv();
	if (*method == NULL) { *method = btrcAndroidMethod(env, btrcAndroidShim, name, "(ILjava/lang/String;)V"); }
	(*env)->PushLocalFrame(env, 8);
	(*env)->CallStaticVoidMethod(env, btrcAndroidShim, *method, (jint)control->handle, btrcAndroidString(env, text));
	BTRC_ANDROID_DONE(env);
}

static void btrcAndroidSetFlag(const char* name, jmethodID* method, BtrcShimControl* control, bool flag) {
	JNIEnv* env = btrcAndroidEnv();
	if (*method == NULL) { *method = btrcAndroidMethod(env, btrcAndroidShim, name, "(IZ)V"); }
	(*env)->PushLocalFrame(env, 8);
	(*env)->CallStaticVoidMethod(env, btrcAndroidShim, *method, (jint)control->handle, (jboolean)flag);
	BTRC_ANDROID_DONE(env);
}

static void btrcAndroidSetColor(const char* name, jmethodID* method, BtrcShimControl* control, bool custom, int red, int green, int blue, int alpha) {
	JNIEnv* env = btrcAndroidEnv();
	if (*method == NULL) { *method = btrcAndroidMethod(env, btrcAndroidShim, name, "(IZIIII)V"); }
	(*env)->CallStaticVoidMethod(env, btrcAndroidShim, *method, (jint)control->handle, (jboolean)custom, (jint)red, (jint)green, (jint)blue, (jint)alpha);
	btrcAndroidFailed(env);
}

void btrcShimControlSetEnabled(BtrcShimControl* control, bool enabled) { static jmethodID method; btrcAndroidSetFlag("controlSetEnabled", &method, control, enabled); }

void btrcShimControlSetToolTip(BtrcShimControl* control, const char* text) { static jmethodID method; btrcAndroidSetText("controlSetToolTip", &method, control, text); }

void btrcShimControlSetAccessibilityLabel(BtrcShimControl* control, const char* label) { static jmethodID method; btrcAndroidSetText("controlSetAccessibilityLabel", &method, control, label); }

void btrcShimControlFocus(BtrcShimControl* control) {
	BTRC_ANDROID_VOID("controlFocus", "(I)V", (jint)control->handle);
}

void btrcShimControlSetFont(BtrcShimControl* control, double size, bool bold) {
	BTRC_ANDROID_VOID("controlSetFont", "(IDZ)V", (jint)control->handle, (jdouble)size, (jboolean)bold);
}

static bool androidSendSymbol(BtrcShimControl* control) {
	bool sent = false;
	BTRC_ANDROID_CALL(env, "buttonSetSymbol", "(ID[D)V");
	jdoubleArray shapes = (*env)->NewDoubleArray(env, control->shapeCount * 7);
	if (shapes != NULL) {
		if (control->shapeCount > 0) { (*env)->SetDoubleArrayRegion(env, shapes, 0, control->shapeCount * 7, control->shapes); }
		if (!btrcAndroidFailed(env)) {
			(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jint)control->handle, (jdouble)control->symbolSize, shapes);
			sent = !btrcAndroidFailed(env);
		}
	}
	BTRC_ANDROID_DONE(env);
	return sent;
}

static bool androidSendItems(BtrcShimControl* control) {
	bool sent = false;
	BTRC_ANDROID_CALL(env, "selectSetItems", "(I[Ljava/lang/String;[Z)V");
	jclass strings = (*env)->FindClass(env, "java/lang/String");
	jobjectArray titles = strings == NULL ? NULL : (*env)->NewObjectArray(env, control->itemCount, strings, NULL);
	jbooleanArray enabled = titles == NULL ? NULL : (*env)->NewBooleanArray(env, control->itemCount);
	bool ready = enabled != NULL;
	for (int index = 0; ready && index < control->itemCount; index++) {
		jstring title = btrcAndroidString(env, control->items[index]);
		if (title == NULL) { ready = false; break; }
		(*env)->SetObjectArrayElement(env, titles, index, title);
		(*env)->DeleteLocalRef(env, title);
		ready = !btrcAndroidFailed(env);
	}
	if (ready && control->itemCount > 0) {
		_Static_assert(sizeof(bool) == sizeof(jboolean), "Android boolean array layout");
		(*env)->SetBooleanArrayRegion(env, enabled, 0, control->itemCount, (const jboolean*)control->itemEnabled);
		ready = !btrcAndroidFailed(env);
	}
	if (ready) {
		(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jint)control->handle, titles, enabled);
		sent = !btrcAndroidFailed(env);
	}
	BTRC_ANDROID_DONE(env);
	return sent;
}

static int btrcAndroidNatural(BtrcShimControl* control, int forWidth, int axis) {
	btrcAndroidSettle(control);
	BTRC_ANDROID_CALL(env, "controlNatural", "(II)[I");
	jintArray size = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)control->handle, (jint)forWidth);
	jint values[2] = {0, 0};
	if (!btrcAndroidFailed(env) && size != NULL) { (*env)->GetIntArrayRegion(env, size, 0, 2, values); }
	BTRC_ANDROID_DONE(env);
	return values[axis];
}

int btrcShimControlNaturalWidth(BtrcShimControl* control) { return btrcAndroidNatural(control, 0, 0); }
int btrcShimControlNaturalHeight(BtrcShimControl* control) { return btrcAndroidNatural(control, 0, 1); }
int btrcShimControlNaturalHeightFor(BtrcShimControl* control, int forWidth) { return btrcAndroidNatural(control, forWidth, 1); }

/* A window and an embedded host transfer the same packed rectangles. */
void btrcAndroidSendPlacement(JNIEnv* env, jclass target, jmethodID method, jint id,
		int count, const int* controls, const float* bounds) {
	jintArray handles = (*env)->NewIntArray(env, count);
	if (handles == NULL) { return; }
	jfloatArray rectangles = (*env)->NewFloatArray(env, count * 8);
	if (rectangles == NULL) { return; }
	if (count > 0) {
		(*env)->SetIntArrayRegion(env, handles, 0, count, controls);
		if ((*env)->ExceptionCheck(env)) { return; }
		(*env)->SetFloatArrayRegion(env, rectangles, 0, count * 8, bounds);
		if ((*env)->ExceptionCheck(env)) { return; }
	}
	(*env)->CallStaticVoidMethod(env, target, method, id, handles, rectangles);
}

static void btrcAndroidFlushPlacement(BtrcShimWindow* window) {
	BTRC_ANDROID_CALL(env, "windowPlace", "(I[I[F)V");
	btrcAndroidSendPlacement(env, btrcAndroidShim, method, (jint)window->id,
		window->placed, window->handles, window->rectangles);
	BTRC_ANDROID_DONE(env);
}

/* The controls as the system draws them, laid over a picture of the content. */
bool btrcShimWindowDrawControls(BtrcShimWindow* window, unsigned char* pixels, int pixelWidth, int pixelHeight) {
	jsize length = androidPixelBytes(pixelWidth, pixelHeight);
	if (pixels == NULL || !length) { return false; }
	bool drawn = false;
	BTRC_ANDROID_CALL(env, "windowDrawControls", "(III)[B");
	jbyteArray picture = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)window->id, (jint)pixelWidth, (jint)pixelHeight);
	if (!btrcAndroidFailed(env) && picture != NULL && (*env)->GetArrayLength(env, picture) == length) {
		jbyte* bytes = (*env)->GetByteArrayElements(env, picture, NULL);
		if (bytes != NULL) {
			androidComposite(pixels, (const unsigned char*)bytes, length);
			(*env)->ReleaseByteArrayElements(env, picture, bytes, JNI_ABORT);
			drawn = true;
		}
	}
	BTRC_ANDROID_DONE(env);
	return drawn;
}

void btrcShimButtonSetTitle(BtrcShimControl* button, const char* title) { static jmethodID method; btrcAndroidSetText("buttonSetTitle", &method, button, title); }

void btrcShimButtonSetCentered(BtrcShimControl* button, bool centered) { static jmethodID method; btrcAndroidSetFlag("buttonSetCentered", &method, button, centered); }

void btrcShimButtonSetBordered(BtrcShimControl* button, bool bordered) { static jmethodID method; btrcAndroidSetFlag("buttonSetBordered", &method, button, bordered); }

void btrcShimButtonSetSelected(BtrcShimControl* button, bool selected) { static jmethodID method; btrcAndroidSetFlag("buttonSetSelected", &method, button, selected); }

void btrcShimButtonSetTransparent(BtrcShimControl* button, bool transparent) { static jmethodID method; btrcAndroidSetFlag("buttonSetTransparent", &method, button, transparent); }

void btrcShimButtonSetRole(BtrcShimControl* button, int role) {
	BTRC_ANDROID_VOID("buttonSetRole", "(II)V", (jint)button->handle, (jint)role);
}

void btrcShimLabelSetText(BtrcShimControl* label, const char* text) { static jmethodID method; btrcAndroidSetText("labelSetText", &method, label, text); }

void btrcShimLabelSetSecondary(BtrcShimControl* label, bool secondary) { static jmethodID method; btrcAndroidSetFlag("labelSetSecondary", &method, label, secondary); }

void btrcShimLabelSetCentered(BtrcShimControl* label, bool centered) { static jmethodID method; btrcAndroidSetFlag("labelSetCentered", &method, label, centered); }

void btrcShimLabelSetWrapping(BtrcShimControl* label, bool wrapping) { static jmethodID method; btrcAndroidSetFlag("labelSetWrapping", &method, label, wrapping); }

void btrcShimLabelSetMonospacedDigits(BtrcShimControl* label, bool enabled) { static jmethodID method; btrcAndroidSetFlag("labelSetMonospacedDigits", &method, label, enabled); }

void btrcShimLabelSetColor(BtrcShimControl* label, bool custom, int red, int green, int blue, int alpha) {
	static jmethodID method;
	btrcAndroidSetColor("labelSetColor", &method, label, custom, red, green, blue, alpha);
}

void btrcShimLabelSetAlignment(BtrcShimControl* label, int alignment) {
	BTRC_ANDROID_VOID("labelSetAlignment", "(II)V", (jint)label->handle, (jint)alignment);
}

void btrcShimSpinnerSetRunning(BtrcShimControl* spinner, bool running) { static jmethodID method; btrcAndroidSetFlag("spinnerSetRunning", &method, spinner, running); }

void btrcShimSpinnerSetColor(BtrcShimControl* spinner, bool custom, int red, int green, int blue, int alpha) {
	static jmethodID method;
	btrcAndroidSetColor("spinnerSetColor", &method, spinner, custom, red, green, blue, alpha);
}

void btrcShimLevelSetValue(BtrcShimControl* level, double value) {
	BTRC_ANDROID_VOID("levelSet", "(IDDD)V", (jint)level->handle, (jdouble)level->warning, (jdouble)level->critical, (jdouble)value);
}

void btrcShimSliderSet(BtrcShimControl* slider, double minimum, double maximum, double step, double value) {
	(void)step;
	BTRC_ANDROID_VOID("sliderSet", "(IDDD)V", (jint)slider->handle, (jdouble)minimum, (jdouble)maximum, (jdouble)value);
}

void btrcShimSliderSetAccentColor(BtrcShimControl* slider, bool custom, int red, int green, int blue, int alpha) {
	static jmethodID method;
	btrcAndroidSetColor("sliderSetAccentColor", &method, slider, custom, red, green, blue, alpha);
}

void btrcShimSliderSetTrackColor(BtrcShimControl* slider, bool custom, int red, int green, int blue, int alpha) {
	static jmethodID method;
	btrcAndroidSetColor("sliderSetTrackColor", &method, slider, custom, red, green, blue, alpha);
}

void btrcShimSelectShow(BtrcShimControl* select, int selected, const char* shown, bool available) {
	btrcAndroidSettle(select);
	BTRC_ANDROID_VOID("selectShow", "(IILjava/lang/String;Z)V", (jint)select->handle, (jint)selected, btrcAndroidString(env, shown), (jboolean)available);
}

void btrcShimSelectDismiss(BtrcShimControl* select) {
	BTRC_ANDROID_VOID("selectDismiss", "(I)V", (jint)select->handle);
}

int btrcShimSelectNaturalWidth(BtrcShimControl* select) { return btrcShimControlNaturalWidth(select); }

void btrcShimTextSet(BtrcShimControl* field, const char* text) { static jmethodID method; btrcAndroidSetText("textSet", &method, field, text); }

void btrcShimTextSetPlaceholder(BtrcShimControl* field, const char* placeholder) { static jmethodID method; btrcAndroidSetText("textSetPlaceholder", &method, field, placeholder); }

void btrcShimTextSetAlignment(BtrcShimControl* field, int alignment) {
	BTRC_ANDROID_VOID("textSetAlignment", "(II)V", (jint)field->handle, (jint)alignment);
}

void btrcShimTextSetBorderless(BtrcShimControl* field, bool borderless) { static jmethodID method; btrcAndroidSetFlag("textSetBorderless", &method, field, borderless); }

void btrcShimPictureSet(BtrcShimControl* picture, const unsigned char* pixels, int width, int height) {
	BTRC_ANDROID_CALL(env, "pictureSet", "(I[BII)V");
	jbyteArray bytes = NULL;
	jsize length = androidPixelBytes(width, height);
	if (pixels != NULL && length > 0) {
		bytes = (*env)->NewByteArray(env, length);
		if (bytes != NULL) { (*env)->SetByteArrayRegion(env, bytes, 0, length, (const jbyte*)pixels); }
	}
	(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jint)picture->handle, bytes, (jint)width, (jint)height);
	BTRC_ANDROID_DONE(env);
}

void btrcShimPictureSetSourceRect(BtrcShimControl* picture, bool active, double x, double y, double width, double height) {
	BTRC_ANDROID_VOID("pictureSetSourceRect", "(IZDDDD)V", (jint)picture->handle, (jboolean)(active ? JNI_TRUE : JNI_FALSE), (jdouble)x, (jdouble)y, (jdouble)width, (jdouble)height);
}

void btrcShimFillSet(BtrcShimControl* fill, int red, int green, int blue, int alpha, double radius) {
	BTRC_ANDROID_VOID("fillSet", "(IIIIID)V", (jint)fill->handle, (jint)red, (jint)green, (jint)blue, (jint)alpha, (jdouble)radius);
}

void btrcShimFillSetBorder(BtrcShimControl* fill, int red, int green, int blue, int alpha, double width) {
	BTRC_ANDROID_VOID("fillSetBorder", "(IIIIID)V", (jint)fill->handle, (jint)red, (jint)green, (jint)blue, (jint)alpha, (jdouble)width);
}

void btrcShimScrollbarSet(BtrcShimControl* bar, double offset, double viewport, double content) {
	BTRC_ANDROID_VOID("scrollbarSet", "(IDDD)V", (jint)bar->handle, (jdouble)offset, (jdouble)viewport, (jdouble)content);
}

void btrcShimSwitchSet(BtrcShimControl* control, bool on) { static jmethodID method; btrcAndroidSetFlag("switchSetOn", &method, control, on); }

void btrcShimSegmentedClear(BtrcShimControl* control) {
	BTRC_ANDROID_VOID("segmentedClear", "(I)V", (jint)control->handle);
}

void btrcShimSegmentedAppend(BtrcShimControl* control, const char* label, const char* symbol, bool enabled) {
	BTRC_ANDROID_VOID("segmentedAppend", "(ILjava/lang/String;Ljava/lang/String;Z)V", (jint)control->handle, btrcAndroidString(env, label), btrcAndroidString(env, symbol), (jboolean)(enabled ? JNI_TRUE : JNI_FALSE));
}

void btrcShimSegmentedSetSelected(BtrcShimControl* control, int index) {
	BTRC_ANDROID_VOID("segmentedSetSelected", "(II)V", (jint)control->handle, (jint)index);
}

void btrcShimSegmentedSetSegmentIcon(BtrcShimControl* control, int index, const char* symbol) {
	BTRC_ANDROID_VOID("segmentedSetSegmentIcon", "(IILjava/lang/String;)V", (jint)control->handle, (jint)index, btrcAndroidString(env, symbol));
}

void btrcShimSegmentedSetSegmentEnabled(BtrcShimControl* control, int index, bool enabled) {
	BTRC_ANDROID_VOID("segmentedSetSegmentEnabled", "(IIZ)V", (jint)control->handle, (jint)index, (jboolean)(enabled ? JNI_TRUE : JNI_FALSE));
}

static BtrcShimWindow* btrcAndroidWindowById(unsigned int windowId) {
	return androidFindWindow(*androidWindows(), windowId);
}

static bool btrcAndroidInjectEmit(void* ctx, const BtrcShimEvent* event, const char* text) {
	(void)ctx;
	return btrcAndroidPush(event, text);
}

bool btrcShimInjectClick(unsigned int windowId, double x, double y, int button, int clickCount) {
	if (btrcAndroidWindowById(windowId) == NULL) { return false; }
	return btrcShimEmitClickEvents(btrcAndroidInjectEmit, NULL, windowId, x, y, button, clickCount);
}

bool btrcShimInjectDrag(unsigned int windowId, double fromX, double fromY, double toX, double toY, int steps) {
	if (btrcAndroidWindowById(windowId) == NULL) { return false; }
	return btrcShimEmitDragEvents(btrcAndroidInjectEmit, NULL, windowId, fromX, fromY, toX, toY, steps);
}

bool btrcShimInjectScroll(unsigned int windowId, double x, double y, double dx, double dy, bool momentum) {
	if (btrcAndroidWindowById(windowId) == NULL) { return false; }
	return btrcShimEmitScrollEvents(btrcAndroidInjectEmit, NULL, windowId, x, y, dx, dy, momentum);
}

bool btrcShimInjectTwoFingerSwipe(unsigned int windowId, double x, double y, double dx, double dy, int steps) {
	if (btrcAndroidWindowById(windowId) == NULL) { return false; }
	double nowSec = (double)btrcShimTicksNS() / 1e9;
	return btrcShimEmitTwoFingerSwipeEvents(btrcAndroidInjectEmit, NULL, windowId, x, y, dx, dy, steps, nowSec);
}

bool btrcShimInjectPinch(unsigned int windowId, double x, double y, double magnification, int steps) {
	if (btrcAndroidWindowById(windowId) == NULL) { return false; }
	double nowSec = (double)btrcShimTicksNS() / 1e9;
	return btrcShimEmitPinchEvents(btrcAndroidInjectEmit, NULL, windowId, x, y, magnification, steps, nowSec);
}

bool btrcShimInjectKey(unsigned int windowId, const char* keyName, const char* text, unsigned int modifiers) {
	if (btrcAndroidWindowById(windowId) == NULL) { return false; }
	return btrcShimEmitKeyEvents(btrcAndroidInjectEmit, NULL, windowId, keyName, text, modifiers);
}
