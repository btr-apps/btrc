/* The driver surface of an Android window's drawn content; ../Shim/ShimSurface.h is the contract. */
#include "../Shim/ShimSurface.h"
#include "AndroidShimPrivate.h"

#include <android/native_window.h>
#include <android/native_window_jni.h>

/* The system makes a window's surface in its own time, after the window is
 * on show: the program's thread waits for it here, briefly. */
enum { BTRC_ANDROID_SURFACE_MILLISECONDS = 5000 };

int btrcAndroidSurfaceGeneration(BtrcShimWindow* window) {
	if (window == NULL) { return 0; }
	static jmethodID method;
	JNIEnv* env = btrcAndroidEnv();
	jclass shim = btrcAndroidShimClass();
	if (method == NULL) { method = btrcAndroidMethod(env, shim, "windowSurfaceGeneration", "(I)I"); }
	jint generation = (*env)->CallStaticIntMethod(env, shim, method, (jint)window->id);
	return btrcAndroidFailed(env) ? 0 : (int)generation;
}

/* The caller retires the previous presenter before requesting a replacement.
 * Acquire first, even if Android reuses the same native window address. */
bool btrcShimWindowSurfaceSource(BtrcShimWindow* window, BtrcGpuSurfaceSource* source) {
	if (window == NULL || source == NULL) { return false; }
	static jmethodID method;
	JNIEnv* env = btrcAndroidEnv();
	jclass shim = btrcAndroidShimClass();
	if (method == NULL) { method = btrcAndroidMethod(env, shim, "windowSurface", "(II)Landroid/view/Surface;"); }
	(*env)->PushLocalFrame(env, 8);
	jobject surface = (*env)->CallStaticObjectMethod(env, shim, method, (jint)window->id, (jint)BTRC_ANDROID_SURFACE_MILLISECONDS);
	ANativeWindow* native = btrcAndroidFailed(env) || surface == NULL ? NULL : ANativeWindow_fromSurface(env, surface);
	(*env)->PopLocalFrame(env, NULL);
	if (native == NULL) { btrcAndroidFail("the window has no surface: it is not on show"); return false; }
	btrcAndroidReleaseNativeWindow(window);
	window->native = native;
	*source = (BtrcGpuSurfaceSource){.kind = BTRC_GPU_SURFACE_ANDROID_WINDOW, .first = window->native, .second = NULL};
	return true;
}

void btrcAndroidReleaseNativeWindow(BtrcShimWindow* window) {
	if (window->native != NULL) { ANativeWindow_release(window->native); window->native = NULL; }
}
