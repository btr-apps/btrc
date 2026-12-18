/* btrc-native-justification: abi — implements the shared Shim C ABI (../Shim) over Android views through JNI; a btrc provider needs the Shim API split into per-OS btrc providers plus Java projection support for class hierarchy, nested listener interfaces and running btrc on the main Looper thread, none of which exist yet (btrc#420). */
/* Drawn views on Android: their elements as virtual views of the window's
 * AccessibilityNodeProvider and their text input through its
 * InputConnection, both kept by dev.btrc.shim.ShimDrawn on the UI thread.
 * After each commit every element of the window crosses to Java; what the
 * accessibility service and the input method do comes back on the queue. */
#include "AndroidShimPrivate.h"
#include "../Shim/ShimAccessibility.h"

#define BTRC_DRAWN_CALL(env, name, signature) \
	static jmethodID method; \
	JNIEnv* env = btrcAndroidEnv(); \
	jclass drawnClass = btrcAndroidDrawnClass(); \
	if (env == NULL || drawnClass == NULL) { return BTRC_DRAWN_FAILED; } \
	if (method == NULL) { method = btrcAndroidMethod(env, drawnClass, name, signature); } \
	(*env)->PushLocalFrame(env, 64)

#define BTRC_DRAWN_DONE(env) \
	btrcAndroidFailed(env); \
	(*env)->PopLocalFrame(env, NULL)

typedef struct DrawnArrays {
	JNIEnv* env;
	jintArray views;
	jlongArray keys;
	jlongArray parents;
	jintArray roles;
	jintArray states;
	jobjectArray labels;
	jobjectArray values;
	jobjectArray hints;
	jfloatArray frames;
	jdoubleArray ranges;
} DrawnArrays;

static void drawnString(JNIEnv* env, jobjectArray array, int at, const char* text) {
	jstring value = btrcAndroidString(env, text);
	(*env)->SetObjectArrayElement(env, array, at, value);
	if (value) { (*env)->DeleteLocalRef(env, value); }
}

static void drawnPublishNode(void* context, int at, unsigned int view, const BtrcShimAccessible* node) {
	DrawnArrays* arrays = context;
	JNIEnv* env = arrays->env;
	jint viewId = (jint)view, role = (jint)node->role, state = (jint)node->state;
	jlong key = (jlong)node->key, parent = (jlong)node->parent;
	jfloat frame[4] = {node->x, node->y, node->width, node->height};
	jdouble range[3] = {node->minimum, node->maximum, node->current};
	(*env)->SetIntArrayRegion(env, arrays->views, at, 1, &viewId);
	(*env)->SetLongArrayRegion(env, arrays->keys, at, 1, &key);
	(*env)->SetLongArrayRegion(env, arrays->parents, at, 1, &parent);
	(*env)->SetIntArrayRegion(env, arrays->roles, at, 1, &role);
	(*env)->SetIntArrayRegion(env, arrays->states, at, 1, &state);
	drawnString(env, arrays->labels, at, node->label);
	drawnString(env, arrays->values, at, node->value);
	drawnString(env, arrays->hints, at, node->hint);
	(*env)->SetFloatArrayRegion(env, arrays->frames, at * 4, 4, frame);
	(*env)->SetDoubleArrayRegion(env, arrays->ranges, at * 3, 3, range);
}

#define BTRC_DRAWN_FAILED
static void drawnTextInput(unsigned int id, bool active, int x, int y, int width, int height) {
	BTRC_DRAWN_CALL(env, "textInput", "(IZFFFF)V");
	(*env)->CallStaticVoidMethod(env, drawnClass, method, (jint)id, active ? JNI_TRUE : JNI_FALSE, (jfloat)x, (jfloat)y, (jfloat)width, (jfloat)height);
	BTRC_DRAWN_DONE(env);
}
#undef BTRC_DRAWN_FAILED

#define BTRC_DRAWN_FAILED false
static bool drawnDeliver(unsigned int id, int kind, const char* text, int start, int length) {
	BTRC_DRAWN_CALL(env, "deliver", "(IILjava/lang/String;II)Z");
	bool done = (*env)->CallStaticBooleanMethod(env, drawnClass, method, (jint)id, (jint)kind, btrcAndroidString(env, text), (jint)start, (jint)length) != JNI_FALSE;
	BTRC_DRAWN_DONE(env);
	return done;
}
#undef BTRC_DRAWN_FAILED

#include "AndroidDrawnPolicy.generated.h"

static jobjectArray btrcDrawnStrings(JNIEnv* env, int count) {
	jclass string = (*env)->FindClass(env, "java/lang/String");
	return string == NULL ? NULL : (*env)->NewObjectArray(env, count, string, NULL);
}

#define BTRC_DRAWN_FAILED
void btrcShimAccessibilityPublished(BtrcShimWindow* window, BtrcShimAccessibleView* changed, bool removed) {
	(void)changed;
	(void)removed;
	int count = drawnOffset(window, NULL);
	BTRC_DRAWN_CALL(env, "publish", "(I[I[J[J[I[I[Ljava/lang/String;[Ljava/lang/String;[Ljava/lang/String;[F[D)V");
	jintArray views = (*env)->NewIntArray(env, count);
	jlongArray keys = (*env)->NewLongArray(env, count);
	jlongArray parents = (*env)->NewLongArray(env, count);
	jintArray roles = (*env)->NewIntArray(env, count);
	jintArray states = (*env)->NewIntArray(env, count);
	jobjectArray labels = btrcDrawnStrings(env, count);
	jobjectArray values = btrcDrawnStrings(env, count);
	jobjectArray hints = btrcDrawnStrings(env, count);
	jfloatArray frames = (*env)->NewFloatArray(env, count * 4);
	jdoubleArray ranges = (*env)->NewDoubleArray(env, count * 3);
	if (views && keys && parents && roles && states && labels && values && hints && frames && ranges) {
		DrawnArrays arrays = {env, views, keys, parents, roles, states, labels, values, hints, frames, ranges};
		drawnPublish(window, &arrays);
		(*env)->CallStaticVoidMethod(env, drawnClass, method, (jint)btrcShimWindowId(window), views, keys, parents, roles, states, labels, values, hints, frames, ranges);
	}
	BTRC_DRAWN_DONE(env);
}

void btrcShimAccessibilitySpeak(BtrcShimWindow* window, const char* text, bool assertive) {
	(void)assertive;
	BTRC_DRAWN_CALL(env, "announce", "(ILjava/lang/String;)V");
	(*env)->CallStaticVoidMethod(env, drawnClass, method, (jint)btrcShimWindowId(window), btrcAndroidString(env, text));
	BTRC_DRAWN_DONE(env);
}

void btrcShimWindowStartTextInput(BtrcShimWindow* window) {
	drawnSetInput(window, true);
}

void btrcShimWindowStopTextInput(BtrcShimWindow* window) {
	drawnSetInput(window, false);
}

void btrcShimWindowClearComposition(BtrcShimWindow* window) {
	BTRC_DRAWN_CALL(env, "clearComposition", "(I)V");
	(*env)->CallStaticVoidMethod(env, drawnClass, method, (jint)window->id);
	BTRC_DRAWN_DONE(env);
}

/* x, y, width and height in window points. */
void btrcShimWindowSetTextInputArea(BtrcShimWindow* window, int x, int y, int width, int height) {
	drawnSetArea(window, x, y, width, height);
}
#undef BTRC_DRAWN_FAILED

#define BTRC_DRAWN_FAILED false
bool btrcShimWindowTextInputActive(BtrcShimWindow* window) { return window->textInput; }

bool btrcShimWindowDeliverText(BtrcShimWindow* window, const char* text) { return drawnSend(window, 1, text, 0, 0); }

bool btrcShimWindowDeliverComposition(BtrcShimWindow* window, const char* text, int start, int length) {
	return drawnSend(window, 2, text, start, length);
}

bool btrcShimWindowDeliverCommand(BtrcShimWindow* window, const char* name) { return drawnSend(window, 3, name, 0, 0); }

/* keyCode is an Android KeyEvent key code. */
bool btrcShimWindowDeliverKey(BtrcShimWindow* window, const char* characters, int keyCode) {
	(void)characters;
	if (window == NULL || keyCode <= 0) { return false; }
	BTRC_DRAWN_CALL(env, "deliverKey", "(II)Z");
	bool done = (*env)->CallStaticBooleanMethod(env, drawnClass, method, (jint)window->id, (jint)keyCode) != JNI_FALSE;
	BTRC_DRAWN_DONE(env);
	return done;
}

bool btrcShimAccessibilityPushAction(BtrcShimWindow* window, unsigned int view, long long key, int action) {
	return drawnPushAction(window, view, key, action);
}

bool btrcShimAccessibilityPlatformPerform(BtrcShimWindow* window, BtrcShimAccessibleView* view, int index, int action) {
	int at = drawnIndex(window, view, index);
	if (at < 0) { return false; }
	BTRC_DRAWN_CALL(env, "perform", "(III)Z");
	bool done = (*env)->CallStaticBooleanMethod(env, drawnClass, method, (jint)window->id, (jint)at, (jint)action) != JNI_FALSE;
	BTRC_DRAWN_DONE(env);
	return done;
}

/* What the provider's AccessibilityNodeInfo says, fields joined by U+001F. */
bool btrcShimAccessibilityPlatformRead(BtrcShimWindow* window, BtrcShimAccessibleView* view, int index, BtrcShimExposed* out) {
	int at = drawnIndex(window, view, index);
	if (at < 0) { return false; }
	BTRC_DRAWN_CALL(env, "read", "(II)Ljava/lang/String;");
	jstring record = (jstring)(*env)->CallStaticObjectMethod(env, drawnClass, method, (jint)window->id, (jint)at);
	bool read = false;
	const char* text = record == NULL ? NULL : (*env)->GetStringUTFChars(env, record, NULL);
	if (text != NULL) {
		read = drawnRead(text, out);
		(*env)->ReleaseStringUTFChars(env, record, text);
	}
	BTRC_DRAWN_DONE(env);
	return read;
}
#undef BTRC_DRAWN_FAILED

const char* btrcShimAccessibilityPlatformName(void) { return "AccessibilityNodeProvider"; }

const char* btrcShimTextInputPlatformName(void) { return "InputConnection"; }

int btrcShimAccessibilityPlatformCount(BtrcShimWindow* window, BtrcShimAccessibleView* view) {
	(void)window;
	return view->count;
}

/* Hit testing is the service's own, over the bounds the provider reports;
 * it finds the innermost element there, as this does. */
long long btrcShimAccessibilityPlatformKeyAt(BtrcShimWindow* window, BtrcShimAccessibleView* view, double x, double y) {
	(void)window;
	BtrcShimAccessible* hit = btrcShimAccessibleHit(view, x, y);
	return hit == NULL ? -1 : hit->key;
}

#define BTRC_DRAWN_FAILED 0.0
/* The caret given the input method, on the screen in pixels. */
double btrcShimWindowTextInputCaret(BtrcShimWindow* window, int component) {
	BTRC_DRAWN_CALL(env, "caret", "(II)F");
	double value = (double)(*env)->CallStaticFloatMethod(env, drawnClass, method, (jint)window->id, (jint)component);
	BTRC_DRAWN_DONE(env);
	return value;
}
#undef BTRC_DRAWN_FAILED
