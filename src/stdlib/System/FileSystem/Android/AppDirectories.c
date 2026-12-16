#include "AppDirectories.h"
#if defined(__ANDROID__)
#include <jni.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

static pthread_mutex_t dirLock = PTHREAD_MUTEX_INITIALIZER;
static JavaVM* dirVm = NULL;
static jobject dirContext = NULL;

JNIEXPORT void JNICALL Java_dev_btrc_filesystem_ApplicationDirectories_nativeInstall(JNIEnv* env, jclass cls, jobject context) {
	(void)cls;
	if (!env || !context) { return; }
	pthread_mutex_lock(&dirLock);
	JavaVM* vm = NULL;
	if ((*env)->GetJavaVM(env, &vm) == JNI_OK) {
		jobject ref = (*env)->NewGlobalRef(env, context);
		if (ref != NULL) {
			if (dirContext != NULL) { (*env)->DeleteGlobalRef(env, dirContext); }
			dirVm = vm;
			dirContext = ref;
		}
	}
	pthread_mutex_unlock(&dirLock);
}

typedef struct {
	JNIEnv* env;
	jobject context;
} AndroidDirSession;

static int androidDirQuery(void* session, const char* method, char* out, size_t capacity);
#include "AppDirectoriesPolicy.generated.h"

static jobject androidDirCall(JNIEnv* env, jobject object, const char* method, const char* signature) {
	jclass cls = (*env)->GetObjectClass(env, object);
	jmethodID mid = cls ? (*env)->GetMethodID(env, cls, method, signature) : NULL;
	if (cls) (*env)->DeleteLocalRef(env, cls);
	jobject value = mid ? (*env)->CallObjectMethod(env, object, mid) : NULL;
	if ((*env)->ExceptionCheck(env)) {
		(*env)->ExceptionClear(env);
		if (value) (*env)->DeleteLocalRef(env, value);
		return NULL;
	}
	return value;
}

static int androidDirQuery(void* session, const char* method, char* out, size_t capacity) {
	AndroidDirSession* binding = session;
	JNIEnv* env = binding->env;
	jobject file = androidDirCall(env, binding->context, method, "()Ljava/io/File;");
	if (!file) return 0;
	jstring path = (jstring)androidDirCall(env, file, "getAbsolutePath", "()Ljava/lang/String;");
	(*env)->DeleteLocalRef(env, file);
	if (!path) return 0;
	const char* text = (*env)->GetStringUTFChars(env, path, NULL);
	int status = androidDirCopy(out, capacity, text);
	if (text) (*env)->ReleaseStringUTFChars(env, path, text);
	(*env)->DeleteLocalRef(env, path);
	return status;
}

int btrcAndroidResolveAppDirs(char* stateOut, size_t stateCap, char* cacheOut, size_t cacheCap, char* configOut, size_t configCap) {
	pthread_mutex_lock(&dirLock);
	JavaVM* vm = dirVm;
	pthread_mutex_unlock(&dirLock);
	if (!vm) return androidDirs(NULL, stateOut, stateCap, cacheOut, cacheCap, configOut, configCap);

	JNIEnv* env = NULL;
	jint status = (*vm)->GetEnv(vm, (void**)&env, JNI_VERSION_1_6);
	bool attached = status == JNI_EDETACHED;
	if (attached) {
		if ((*vm)->AttachCurrentThread(vm, &env, NULL) != JNI_OK) return 0;
	} else if (status != JNI_OK || !env) {
		return 0;
	}
	/* A replacement context can release the old global reference at any
	 * time. Hold a local reference across all three calls on this thread. */
	pthread_mutex_lock(&dirLock);
	jobject context = dirVm == vm && dirContext ? (*env)->NewLocalRef(env, dirContext) : NULL;
	pthread_mutex_unlock(&dirLock);
	int result = 0;
	if (context) {
		AndroidDirSession session = {env, context};
		result = androidDirs(&session, stateOut, stateCap, cacheOut, cacheCap, configOut, configCap);
		(*env)->DeleteLocalRef(env, context);
	}
	if (attached) (*vm)->DetachCurrentThread(vm);
	return result;
}
#else
int btrcAndroidResolveAppDirs(char* stateOut, size_t stateCap, char* cacheOut, size_t cacheCap, char* configOut, size_t configCap) {
	(void)stateOut; (void)stateCap; (void)cacheOut; (void)cacheCap; (void)configOut; (void)configCap;
	return 0;
}
#endif
