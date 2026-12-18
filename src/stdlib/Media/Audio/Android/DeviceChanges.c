/* btrc-native-justification: abi — feeds the process-wide change count of the
 * shared C core (Changes/AudioChanges.c) that Native.AudioProvider reads on
 * Android and iOS, which only C can reach until Android has its own provider. */
/* AudioManager's reports for AudioDeviceWatcher, through the Java class
 * dev.btrc.media.AudioDeviceChanges: an AudioDeviceCallback on a handler
 * thread of its own calls nativeChanged when devices arrive or leave. */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "../Changes/AudioChangesPrivate.h"
#include <jni.h>
#include <pthread.h>

static struct {
    pthread_mutex_t lock;
    JavaVM *vm;
    jclass type;
} bridge = {.lock = PTHREAD_MUTEX_INITIALIZER};

JNIEXPORT void JNICALL Java_dev_btrc_media_AudioDeviceChanges_nativeInstall(JNIEnv *env, jclass type) {
    pthread_mutex_lock(&bridge.lock);
    if (!bridge.type && (*env)->GetJavaVM(env, &bridge.vm) == JNI_OK) bridge.type = (*env)->NewGlobalRef(env, type);
    pthread_mutex_unlock(&bridge.lock);
}

JNIEXPORT void JNICALL Java_dev_btrc_media_AudioDeviceChanges_nativeChanged(JNIEnv *env, jclass type) {
    (void)env;
    (void)type;
    btrcAudioChangesReport();
}

/* Calls a static method of the Java class from the watcher's thread. Returns
 * -1 when the activity never installed the class. */
static int call(const char *name, const char *signature) {
    pthread_mutex_lock(&bridge.lock);
    jclass type = bridge.type;
    JavaVM *vm = bridge.vm;
    pthread_mutex_unlock(&bridge.lock);
    if (!type) return -1;
    JNIEnv *env = NULL;
    int attached = 0;
    jint status = (*vm)->GetEnv(vm, (void **)&env, JNI_VERSION_1_6);
    if (status == JNI_EDETACHED) {
        status = (*vm)->AttachCurrentThread(vm, &env, NULL);
        attached = status == JNI_OK;
    }
    if (status != JNI_OK) return -1;
    int result = 0;
    jmethodID method = (*env)->GetStaticMethodID(env, type, name, signature);
    if (method && signature[2] == 'Z')
        result = (*env)->CallStaticBooleanMethod(env, type, method) ? 1 : 0;
    else if (method)
        (*env)->CallStaticVoidMethod(env, type, method);
    if ((*env)->ExceptionCheck(env)) {
        (*env)->ExceptionClear(env);
        result = 0;
    }
    if (attached) (*vm)->DetachCurrentThread(vm);
    return result;
}

int btrcPlatformAudioChangesStart(void) { return call("start", "()Z") == 1; }

void btrcPlatformAudioChangesStop(void) { call("stop", "()V"); }
