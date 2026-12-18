/* btrc-native-justification: abi — implements the shared Shim C ABI (../Shim) over Android views through JNI; a btrc provider needs the Shim API split into per-OS btrc providers plus Java projection support for class hierarchy, nested listener interfaces and running btrc on the main Looper thread, none of which exist yet (btrc#420). */
#include "AndroidShimPrivate.h"
#include "../Shim/Menu.h"

bool btrcAndroidPackMenu(JNIEnv* env, BtrcShimMenu* menu, jintArray* fields, jobjectArray* labels);

_Static_assert(BTRC_SHIM_EVENT_MENU_CHOSEN == 42 && BTRC_SHIM_EVENT_MENU_DISMISSED == 43, "ShimMenus.java menu events");

bool btrcShimHasMenuBar(void) { return true; }
bool btrcShimHasContextMenus(void) { return true; }

bool btrcShimMenuPresent(BtrcShimMenu *menu, BtrcShimWindow *window, double x, double y) {
    if (!menu || (!menu->bar && !window)) return false;
    JNIEnv *env = btrcAndroidEnv();
    jclass shim = btrcAndroidShimClass();
    if (!env || !shim || (*env)->PushLocalFrame(env, 12) < 0) return false;
    bool ok = false;
    jintArray values;
    jobjectArray labels;
    if (!btrcAndroidPackMenu(env, menu, &values, &labels)) goto done;
    jmethodID show = btrcAndroidMethod(env, shim, "presentMenu", "(IZIDD[I[Ljava/lang/String;)Z");
    ok = (*env)->CallStaticBooleanMethod(env, shim, show, (jint)menu->token, (jboolean)menu->bar,
                    (jint)(window ? window->id : 0), (jdouble)x, (jdouble)y, values, labels) == JNI_TRUE;
done:
    if (btrcAndroidFailed(env)) ok = false;
    (*env)->PopLocalFrame(env, NULL);
    if (ok) menu->platform = menu;
    return ok;
}

void btrcShimMenuDismiss(BtrcShimMenu *menu) {
    if (!menu || !menu->platform) return;
    menu->platform = NULL;
    JNIEnv *env = btrcAndroidEnv();
    jclass shim = btrcAndroidShimClass();
    if (!env || !shim) return;
    jmethodID close = btrcAndroidMethod(env, shim, "dismissMenu", "(I)V");
    (*env)->CallStaticVoidMethod(env, shim, close, (jint)menu->token);
    btrcAndroidFailed(env);
}
