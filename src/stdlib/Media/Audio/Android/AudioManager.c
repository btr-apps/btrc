/* btrc-native-justification: abi — the AAudio policy in C lists devices through
 * AudioManager over raw JNI because the shared Native audio core calls it from
 * C; it moves to the Java projection with an Android btrc provider (#420). */
#include "AudioManager.h"
#include "AAudioPrivate.h"
#include <pthread.h>

static pthread_mutex_t applicationLock = PTHREAD_MUTEX_INITIALIZER;
static JavaVM *applicationVM;
static jobject application;

static JNIEnv *managerAttach(JavaVM *vm, bool *ours) {
    JNIEnv *env = NULL;
    jint status = (*vm)->GetEnv(vm, (void **)&env, JNI_VERSION_1_6);
    if (status == JNI_EDETACHED) {
        if ((*vm)->AttachCurrentThread(vm, &env, NULL) != JNI_OK) return NULL;
        *ours = true;
    } else if (status != JNI_OK) return NULL;
    return env;
}
static void managerDetach(JavaVM *vm) { (*vm)->DetachCurrentThread(vm); }
static bool managerPush(JNIEnv *env, int slots) { return (*env)->PushLocalFrame(env, slots) == JNI_OK; }
static void managerPop(JNIEnv *env) { (*env)->PopLocalFrame(env, NULL); }
static bool clearException(JNIEnv *env) {
    if (!(*env)->ExceptionCheck(env)) return false;
    (*env)->ExceptionClear(env);
    return true;
}

static bool retainApplication(JavaVM *vm, JNIEnv *env, jobject app) {
    pthread_mutex_lock(&applicationLock);
    if (!application) {
        application = (*env)->NewGlobalRef(env, app);
        if (application) applicationVM = vm;
    }
    bool retained = application && vm == applicationVM;
    pthread_mutex_unlock(&applicationLock);
    return retained;
}
static JavaVM *vmForControl(void) {
    pthread_mutex_lock(&applicationLock);
    JavaVM *vm = applicationVM;
    pthread_mutex_unlock(&applicationLock);
    return vm;
}
static jobject applicationContext(void) { return application; }
static jclass managerClass(JNIEnv *env, const char *name) { return (*env)->FindClass(env, name); }
static jclass managerClassOf(JNIEnv *env, jobject object) { return (*env)->GetObjectClass(env, object); }
static jmethodID managerMethod(JNIEnv *env, jclass cls, const char *name, const char *signature) {
    return (*env)->GetMethodID(env, cls, name, signature);
}
static jstring managerString(JNIEnv *env, const char *text) { return (*env)->NewStringUTF(env, text); }
static jobject managerObject(JNIEnv *env, jobject object, jmethodID method) {
    return (*env)->CallObjectMethod(env, object, method);
}
static jobject managerObjectWithString(JNIEnv *env, jobject object, jmethodID method, jstring text) {
    return (*env)->CallObjectMethod(env, object, method, text);
}
static jobjectArray managerDevices(JNIEnv *env, jobject manager, jmethodID method, int filter) {
    return (*env)->CallObjectMethod(env, manager, method, (jint)filter);
}
static int managerPermission(JNIEnv *env, jmethodID method, jstring name) {
    return (*env)->CallIntMethod(env, application, method, name);
}
static jobject managerElement(JNIEnv *env, jobjectArray list, int index) {
    return (*env)->GetObjectArrayElement(env, list, index);
}
static int managerLength(JNIEnv *env, jarray list) { return (*env)->GetArrayLength(env, list); }
static int managerId(JNIEnv *env, jobject device, jmethodID method) {
    return (*env)->CallIntMethod(env, device, method);
}
static bool managerDirection(JNIEnv *env, jobject device, jmethodID method) {
    return (*env)->CallBooleanMethod(env, device, method);
}
static void managerBytes(JNIEnv *env, jbyteArray bytes, int count, char *name) {
    (*env)->GetByteArrayRegion(env, bytes, 0, count, (jbyte *)name);
}
static int managerValue(JNIEnv *env, jintArray list, int index) {
    jint entry = 0;
    (*env)->GetIntArrayRegion(env, list, index, 1, &entry);
    return entry;
}

#include "AudioManagerPolicy.generated.h"

_Static_assert((int)AM_OK == AudioOK && (int)AM_INVALID == AudioInvalid &&
               (int)AM_UNAVAILABLE == AudioUnavailable && (int)AM_FAILED == AudioFailed, "AudioManager status ABI");

int btrcAudioAndroidInstall(JavaVM *vm, jobject context) { return managerInstall(vm, context); }
int btrcPlatformAudioEnumerate(BtrcAudioInventory devices) { return managerEnumerate(devices); }
