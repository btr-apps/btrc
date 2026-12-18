/* btrc-native-justification: bootstrap — ART enters the program through this JNI_OnLoad and ShimActivity.nativeMain, and it implements the shared Shim C ABI (../Shim) over Android views through JNI; a btrc provider needs the Shim API split into per-OS btrc providers plus Java projection support for class hierarchy, nested listener interfaces and running btrc on the main Looper thread, none of which exist yet (btrc#420). */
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

#include "../Shim/ShimEventQueuePolicy.generated.h"

static struct {
	BtrcShimEvent events[SHIM_QUEUE_CAPACITY];
	ShimEventQueue queue;
	pthread_mutex_t lock;
	pthread_cond_t arrived;
	bool (*accept)(const BtrcShimEvent* event);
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

static AndroidQueueState* androidQueueState(void) {
	static AndroidQueueState state = {
		.events = btrcAndroidQueue.events, .capacity = SHIM_QUEUE_CAPACITY, .count = &btrcAndroidQueue.queue.count
	};
	return &state;
}

static void androidQueueLock(void) { pthread_mutex_lock(&btrcAndroidQueue.lock); }
static void androidQueueUnlock(void) { pthread_mutex_unlock(&btrcAndroidQueue.lock); }
static void androidNotify(void) { pthread_cond_broadcast(&btrcAndroidQueue.arrived); }
static bool androidAccepts(const BtrcShimEvent* event) { return !btrcAndroidQueue.accept || btrcAndroidQueue.accept(event); }
static bool androidEnqueue(const AndroidEventBatch* batch, const char* text, bool touch) {
	return shimEnqueue(&btrcAndroidQueue.queue, batch, batch->count, text, touch);
}
static int androidPop(BtrcShimEvent* event) { return shimDequeue(&btrcAndroidQueue.queue, event); }
static int androidQueued(unsigned int first, unsigned int last) { return shimQueued(&btrcAndroidQueue.queue, first, last); }
static void androidDiscard(unsigned int user) { shimDiscard(&btrcAndroidQueue.queue, true, 0u, user); }

void btrcAndroidQueueFilter(bool (*accept)(const BtrcShimEvent* event)) {
	androidQueueLock();
	btrcAndroidQueue.accept = accept;
	androidQueueUnlock();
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
static bool androidRedirect(bool errorStream, const char* path) {
	FILE* stream = errorStream ? stderr : stdout;
	int descriptor = errorStream ? STDERR_FILENO : STDOUT_FILENO;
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

static int androidPinDirectory(void) { return open(".", O_RDONLY | O_DIRECTORY | O_CLOEXEC); }
static void androidFinishProgram(int directory, const char* path, int result) {
	fflush(stdout);
	fflush(stderr);
	if (directory < 0) { return; }
	int status = openat(directory, path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0666);
	if (status >= 0) { dprintf(status, "%d\n", result); close(status); }
	close(directory);
}

extern int btrcAudioAndroidInstall(JavaVM*, jobject) __attribute__((weak));

JNIEXPORT jint JNICALL Java_dev_btrc_shim_ShimActivity_nativeMain(JNIEnv* env, jobject activity, jstring directory, jobjectArray arguments) {
	if (btrcAudioAndroidInstall && btrcAudioAndroidInstall(btrcAndroidMachine, activity) != 0) { return ANDROID_LAUNCH_FAILED; }
	char* home = btrcAndroidText(env, directory);
	if (!home) { return ANDROID_LAUNCH_FAILED; }
	return androidLaunch(env, home, arguments, (*env)->GetArrayLength(env, arguments));
}

static bool androidHasThread(void) { return btrcAndroidStarted; }
static bool androidCurrentThread(void) { return pthread_equal(btrcAndroidThread, pthread_self()) != 0; }
static bool androidHasEnv(void) { return btrcAndroidEnv() != NULL; }
static void androidBindThread(void) {
	btrcAndroidThread = pthread_self();
	btrcAndroidStarted = true;
}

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

static void androidTitle(int id, const char* title) {
	BTRC_ANDROID_VOID("windowSetTitle", "(ILjava/lang/String;)V", (jint)id, btrcAndroidString(env, title));
}

static void androidReadPixelSize(BtrcShimWindow* window, int* size) {
	BTRC_ANDROID_CALL(env, "windowPixelSize", "(I)[I");
	jintArray values = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)window->id);
	if (!btrcAndroidFailed(env) && values != NULL) { (*env)->GetIntArrayRegion(env, values, 0, 2, size); }
	BTRC_ANDROID_DONE(env);
}

static int androidDisplayRate(int id) {
	BTRC_ANDROID_RESULT(jint, CallStaticIntMethod, "windowRefreshRateMillihertz", "(I)I", (jint)id);
}

static long long androidDisplayId(int id) {
	BTRC_ANDROID_RESULT(jlong, CallStaticLongMethod, "windowDisplayId", "(I)J", (jint)id);
}

static AndroidInsets androidReadInsets(int id) {
	AndroidInsets result = {0};
	BTRC_ANDROID_CALL(env, "windowSafeAreaInsets", "(I)[F");
	jfloatArray arr = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)id);
	if (!btrcAndroidFailed(env) && arr != NULL && (*env)->GetArrayLength(env, arr) >= 4) {
		jfloat raw[4];
		(*env)->GetFloatArrayRegion(env, arr, 0, 4, raw);
		if (!btrcAndroidFailed(env)) { result = (AndroidInsets){raw[0], raw[1], raw[2], raw[3]}; }
	}
	BTRC_ANDROID_DONE(env);
	return result;
}

static int androidInputModality(void) {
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

static bool androidSendCursor(int id, const unsigned char* rgba, int bytes, int width, int height, int hotX, int hotY, double scale) {
	BTRC_ANDROID_CALL(env, "windowSetPixelCursor", "(I[BIIIID)Z");
	jbyteArray pixels = NULL;
	bool set = false;
	if (rgba != NULL) {
		pixels = (*env)->NewByteArray(env, bytes);
		if (pixels != NULL) { (*env)->SetByteArrayRegion(env, pixels, 0, bytes, (const jbyte*)rgba); }
	}
	if (!btrcAndroidFailed(env) && (rgba == NULL || pixels != NULL)) {
		set = (*env)->CallStaticBooleanMethod(env, btrcAndroidShim, method, (jint)id, pixels, (jint)width, (jint)height, (jint)hotX, (jint)hotY, (jdouble)scale) != JNI_FALSE;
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

static int androidConfirm(const char* title, const char* message, const char* packedButtons, int count) {
	BTRC_ANDROID_CALL(env, "windowConfirm", "(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;I)I");
	jint chosen = (*env)->CallStaticIntMethod(env, btrcAndroidShim, method,
		btrcAndroidString(env, title), btrcAndroidString(env, message),
		btrcAndroidString(env, packedButtons), (jint)count);
	BTRC_ANDROID_DONE(env);
	return (int)chosen;
}

static char* androidPrompt(const char* title, const char* message, const char* defaultValue, const char* placeholder, const char* confirmLabel, const char* cancelLabel) {
	char* result = NULL;
	BTRC_ANDROID_CALL(env, "windowPrompt", "(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;");
	jstring entered = (jstring)(*env)->CallStaticObjectMethod(
		env, btrcAndroidShim, method,
		btrcAndroidString(env, title),
		btrcAndroidString(env, message),
		btrcAndroidString(env, defaultValue),
		btrcAndroidString(env, placeholder),
		btrcAndroidString(env, confirmLabel),
		btrcAndroidString(env, cancelLabel)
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

static unsigned char* androidRasterize(const char* text, double pixelSize, bool bold, int lineHeight, int* width, int* height) {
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
	return pixels;
}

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

/* Android brings an activity forward only at the person's request. */
bool btrcShimApplicationActivate(void) { return false; }

static bool androidPickerReady(void) {
	return btrcAndroidShim && btrcAndroidEnv();
}

static int androidOpenPicker(int mode, const char* title, const char* filters) {
	BTRC_ANDROID_CALL(env, "openFileDialog", "(ILjava/lang/String;Ljava/lang/String;)I");
	jstring label = btrcAndroidString(env, title);
	jstring types = label ? btrcAndroidString(env, filters) : NULL;
	jint id = types ? (*env)->CallStaticIntMethod(env, btrcAndroidShim, method, (jint)mode, label, types) : 0;
	if (btrcAndroidFailed(env)) { id = 0; }
	(*env)->PopLocalFrame(env, NULL);
	return id;
}

static int androidPickerState(int id) {
	BTRC_ANDROID_CALL(env, "fileDialogState", "(I)I");
	jint state = (*env)->CallStaticIntMethod(env, btrcAndroidShim, method, (jint)id);
	if (btrcAndroidFailed(env)) { state = -1; }
	(*env)->PopLocalFrame(env, NULL);
	return state;
}

static int androidPickerCount(int id) {
	BTRC_ANDROID_CALL(env, "fileDialogPathCount", "(I)I");
	jint count = (*env)->CallStaticIntMethod(env, btrcAndroidShim, method, (jint)id);
	if (btrcAndroidFailed(env)) { count = -1; }
	(*env)->PopLocalFrame(env, NULL);
	return count;
}

static char* androidPickerError(int id) {
	BTRC_ANDROID_CALL(env, "fileDialogError", "(I)Ljava/lang/String;");
	jstring value = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)id);
	char* text = btrcAndroidFailed(env) ? NULL : btrcAndroidText(env, value);
	BTRC_ANDROID_DONE(env);
	return text;
}

static char* androidReadPath(int id, int index) {
	BTRC_ANDROID_CALL(env, "fileDialogPathAt", "(II)Ljava/lang/String;");
	jstring value = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)id, (jint)index);
	char* text = btrcAndroidFailed(env) ? NULL : btrcAndroidText(env, value);
	BTRC_ANDROID_DONE(env);
	return text;
}

static void androidClosePicker(int id) {
	BTRC_ANDROID_VOID("fileDialogRelease", "(I)V", (jint)id);
}

static AndroidPointer androidPointer(unsigned int window) {
	AndroidPointer result = {0};
	BTRC_ANDROID_CALL(env, "windowPointer", "(I)[F");
	jfloatArray where = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)window);
	if (!btrcAndroidFailed(env) && where != NULL && (*env)->GetArrayLength(env, where) >= 3) {
		jfloat values[3];
		(*env)->GetFloatArrayRegion(env, where, 0, 3, values);
		if (!btrcAndroidFailed(env)) { result = (AndroidPointer){true, values[0], values[1], values[2]}; }
	}
	BTRC_ANDROID_DONE(env);
	return result;
}

static bool androidTextFocused(unsigned int window) {
	BTRC_ANDROID_RESULT(jboolean, CallStaticBooleanMethod, "windowTextFocused", "(I)Z", (jint)window);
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

/* Each slot belongs to one Java method for the lifetime of the class.
 * Only the program thread writes this cache. No View is retained here. */
static jmethodID androidProperty(JNIEnv* env, int slot, const char* name, const char* signature) {
	static jmethodID methods[ANDROID_PROPERTY_COUNT];
	if (!methods[slot]) { methods[slot] = btrcAndroidMethod(env, btrcAndroidShim, name, signature); }
	return methods[slot];
}

#define BTRC_ANDROID_PROPERTY(signature) \
	JNIEnv* env = btrcAndroidEnv(); \
	if (!env || !btrcAndroidShim || (unsigned)slot >= ANDROID_PROPERTY_COUNT) { return; } \
	jmethodID method = androidProperty(env, slot, name, signature)

/* Scalar arguments create no JNI local references. */
#define BTRC_ANDROID_SCALAR(signature, ...) \
	BTRC_ANDROID_PROPERTY(signature); \
	(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, __VA_ARGS__); \
	btrcAndroidFailed(env)

static void androidSetFlag(int handle, int slot, const char* name, bool flag) {
	BTRC_ANDROID_SCALAR("(IZ)V", (jint)handle, (jboolean)flag);
}

static void androidSetValue(int handle, int slot, const char* name, int value) {
	BTRC_ANDROID_SCALAR("(II)V", (jint)handle, (jint)value);
}

static void androidSetAction(int handle, int slot, const char* name) {
	BTRC_ANDROID_SCALAR("(I)V", (jint)handle);
}

static void androidSetColor(int handle, int slot, const char* name, bool custom, int red, int green, int blue, int alpha) {
	BTRC_ANDROID_SCALAR("(IZIIII)V", (jint)handle, (jboolean)custom, (jint)red, (jint)green, (jint)blue, (jint)alpha);
}

static void androidSetRange(int handle, int slot, const char* name, double first, double second, double third) {
	BTRC_ANDROID_SCALAR("(IDDD)V", (jint)handle, (jdouble)first, (jdouble)second, (jdouble)third);
}

static void androidSetFill(int handle, int slot, const char* name, int red, int green, int blue, int alpha, double value) {
	BTRC_ANDROID_SCALAR("(IIIIID)V", (jint)handle, (jint)red, (jint)green, (jint)blue, (jint)alpha, (jdouble)value);
}

static void androidSetFont(int handle, int slot, const char* name, double size, bool bold) {
	BTRC_ANDROID_SCALAR("(IDZ)V", (jint)handle, (jdouble)size, (jboolean)bold);
}

static void androidSetText(int handle, int slot, const char* name, const char* text) {
	BTRC_ANDROID_PROPERTY("(ILjava/lang/String;)V");
	jstring value = btrcAndroidString(env, text);
	if (value) {
		(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jint)handle, value);
		(*env)->DeleteLocalRef(env, value);
	}
	btrcAndroidFailed(env);
}

static void androidSetSelect(int handle, int slot, const char* name, int selected, const char* shown, bool available) {
	BTRC_ANDROID_PROPERTY("(IILjava/lang/String;Z)V");
	jstring value = btrcAndroidString(env, shown);
	if (value) {
		(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jint)handle, (jint)selected, value, (jboolean)available);
		(*env)->DeleteLocalRef(env, value);
	}
	btrcAndroidFailed(env);
}

#undef BTRC_ANDROID_SCALAR
#undef BTRC_ANDROID_PROPERTY

static bool androidSendSymbol(int handle, double size, const double* data, int length) {
	bool sent = false;
	BTRC_ANDROID_CALL(env, "buttonSetSymbol", "(ID[D)V");
	jdoubleArray shapes = (*env)->NewDoubleArray(env, length);
	if (shapes != NULL) {
		if (length > 0) { (*env)->SetDoubleArrayRegion(env, shapes, 0, length, data); }
		if (!btrcAndroidFailed(env)) {
			(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jint)handle, (jdouble)size, shapes);
			sent = !btrcAndroidFailed(env);
		}
	}
	BTRC_ANDROID_DONE(env);
	return sent;
}

static bool androidWriteTitle(void* opaque, void* titles, int index, const char* text) {
	JNIEnv* env = opaque;
	jstring title = btrcAndroidString(env, text);
	if (!title) { return false; }
	(*env)->SetObjectArrayElement(env, titles, index, title);
	(*env)->DeleteLocalRef(env, title);
	return !btrcAndroidFailed(env);
}

static bool androidSendItems(int handle, int count, char** names, const bool* flags) {
	_Static_assert(sizeof(bool) == sizeof(jboolean), "Android boolean array layout");
	BTRC_ANDROID_CALL(env, "selectSetItems", "(I[Ljava/lang/String;[Z)V");
	jclass strings = (*env)->FindClass(env, "java/lang/String");
	jobjectArray titles = strings == NULL ? NULL : (*env)->NewObjectArray(env, count, strings, NULL);
	jbooleanArray enabled = titles == NULL ? NULL : (*env)->NewBooleanArray(env, count);
	bool ready = enabled && androidCopyTitles(env, titles, names, count);
	if (ready && count > 0) {
		(*env)->SetBooleanArrayRegion(env, enabled, 0, count, (const jboolean*)flags);
		ready = !btrcAndroidFailed(env);
	}
	if (ready) {
		(*env)->CallStaticVoidMethod(env, btrcAndroidShim, method, (jint)handle, titles, enabled);
		ready = !btrcAndroidFailed(env);
	}
	BTRC_ANDROID_DONE(env);
	return ready;
}

static AndroidMeasurement androidMeasure(int handle, int forWidth) {
	BTRC_ANDROID_CALL(env, "controlNatural", "(II)[I");
	jintArray size = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)handle, (jint)forWidth);
	jint values[2] = {0, 0};
	if (!btrcAndroidFailed(env) && size != NULL) { (*env)->GetIntArrayRegion(env, size, 0, 2, values); }
	BTRC_ANDROID_DONE(env);
	return (AndroidMeasurement){values[0], values[1]};
}

/* A window and an embedded host transfer the same packed rectangles. */
void btrcAndroidSendPlacement(JNIEnv* env, jclass target, jmethodID method, jint id,
		int count, const int* controls, const float* bounds) {
	int length = androidPlacementLength(count);
	if (length < 0) { return; }
	jintArray handles = (*env)->NewIntArray(env, count);
	if (handles == NULL) { return; }
	jfloatArray rectangles = (*env)->NewFloatArray(env, length);
	if (rectangles == NULL) { return; }
	if (count > 0) {
		(*env)->SetIntArrayRegion(env, handles, 0, count, controls);
		if ((*env)->ExceptionCheck(env)) { return; }
		(*env)->SetFloatArrayRegion(env, rectangles, 0, length, bounds);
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

static bool androidDrawControls(int id, unsigned char* pixels, int pixelWidth, int pixelHeight, int length) {
	bool drawn = false;
	BTRC_ANDROID_CALL(env, "windowDrawControls", "(III)[B");
	jbyteArray picture = (*env)->CallStaticObjectMethod(env, btrcAndroidShim, method, (jint)id, (jint)pixelWidth, (jint)pixelHeight);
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

void btrcShimSegmentedAppend(BtrcShimControl* control, const char* label, const char* symbol, bool enabled) {
	BTRC_ANDROID_VOID("segmentedAppend", "(ILjava/lang/String;Ljava/lang/String;Z)V", (jint)control->handle, btrcAndroidString(env, label), btrcAndroidString(env, symbol), (jboolean)(enabled ? JNI_TRUE : JNI_FALSE));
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
