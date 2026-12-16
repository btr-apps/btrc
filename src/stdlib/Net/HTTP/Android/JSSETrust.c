/* Android's CertificateFactory decodes X.509; TrustManagerFactory builds and
 * validates chains. The explicitly selected bundle is private to this request.
 * Do not change the VM's default trust manager or socket factory. */
#define _POSIX_C_SOURCE 200809L
#include "JSSETrust.h"
#include "JSSEName.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static jobject fromName(JNIEnv *env, jclass type, const char *descriptor, const char *name) {
    jmethodID method = (*env)->GetStaticMethodID(env, type, "getInstance", descriptor);
    if (!method) return NULL;
    jstring value = (*env)->NewStringUTF(env, name);
    if (!value) return NULL;
    jobject result = (*env)->CallStaticObjectMethod(env, type, method, value);
    return (*env)->ExceptionCheck(env) ? NULL : result;
}

static jobject emptyStore(JNIEnv *env) {
    jclass type = (*env)->FindClass(env, "java/security/KeyStore");
    if (!type) return NULL;
    jmethodID defaultType = (*env)->GetStaticMethodID(env, type, "getDefaultType", "()Ljava/lang/String;");
    if (!defaultType) return NULL;
    jstring name = (*env)->CallStaticObjectMethod(env, type, defaultType);
    if ((*env)->ExceptionCheck(env) || !name) return NULL;
    jmethodID instance = (*env)->GetStaticMethodID(env, type, "getInstance", "(Ljava/lang/String;)Ljava/security/KeyStore;");
    if (!instance) return NULL;
    jobject store = (*env)->CallStaticObjectMethod(env, type, instance, name);
    if ((*env)->ExceptionCheck(env)) return NULL;
    if (!store) return NULL;
    jmethodID load = (*env)->GetMethodID(env, type, "load", "(Ljava/io/InputStream;[C)V");
    if (!load) return NULL;
    (*env)->CallVoidMethod(env, store, load, NULL, NULL);
    return (*env)->ExceptionCheck(env) ? NULL : store;
}

jobject btrcJSSEContext(JNIEnv *env, jobject store) {
    jclass managers = (*env)->FindClass(env, "javax/net/ssl/TrustManagerFactory");
    if (!managers) return NULL;
    jmethodID algorithm = (*env)->GetStaticMethodID(env, managers, "getDefaultAlgorithm", "()Ljava/lang/String;");
    if (!algorithm) return NULL;
    jstring name = (*env)->CallStaticObjectMethod(env, managers, algorithm);
    if ((*env)->ExceptionCheck(env) || !name) return NULL;
    jmethodID instance = (*env)->GetStaticMethodID(env, managers, "getInstance", "(Ljava/lang/String;)Ljavax/net/ssl/TrustManagerFactory;");
    if (!instance) return NULL;
    jobject factory = (*env)->CallStaticObjectMethod(env, managers, instance, name);
    if ((*env)->ExceptionCheck(env) || !factory) return NULL;
    jmethodID init = (*env)->GetMethodID(env, managers, "init", "(Ljava/security/KeyStore;)V");
    if (!init) return NULL;
    (*env)->CallVoidMethod(env, factory, init, store);
    if ((*env)->ExceptionCheck(env)) return NULL;
    jmethodID trusted = (*env)->GetMethodID(env, managers, "getTrustManagers", "()[Ljavax/net/ssl/TrustManager;");
    if (!trusted) return NULL;
    jobject trust = (*env)->CallObjectMethod(env, factory, trusted);
    if ((*env)->ExceptionCheck(env) || !trust) return NULL;
    jclass ssl = (*env)->FindClass(env, "javax/net/ssl/SSLContext");
    if (!ssl) return NULL;
    jobject context = fromName(env, ssl, "(Ljava/lang/String;)Ljavax/net/ssl/SSLContext;", "TLS");
    if (!context) return NULL;
    jmethodID configure = (*env)->GetMethodID(env, ssl, "init", "([Ljavax/net/ssl/KeyManager;[Ljavax/net/ssl/TrustManager;Ljava/security/SecureRandom;)V");
    if (!configure) return NULL;
    (*env)->CallVoidMethod(env, context, configure, NULL, trust, NULL);
    return (*env)->ExceptionCheck(env) ? NULL : context;
}

struct Reader {
    jobject factory, store;
    jclass stream;
    jmethodID init, cert, add;
    JNIEnv *env;
    jobject certificate;
};

static int jsseFinishRoot(void *reader, const char *alias) {
    struct Reader *r = reader;
    JNIEnv *env = r->env;
    int status = 0;
    if (alias) {
        jstring key = (*env)->NewStringUTF(env, alias);
        if (key) (*env)->CallVoidMethod(env, r->store, r->add, key, r->certificate);
        if (!key || (*env)->ExceptionCheck(env)) {
            (*env)->ExceptionClear(env);
            status = -2;
        }
    }
    (*env)->PopLocalFrame(env, NULL);
    return status;
}

static int jsseDecodeRoot(void *reader, const char *pem, int size, bool indexed, unsigned int *hash) {
    struct Reader *r = reader;
    JNIEnv *env = r->env;
    if ((*env)->PushLocalFrame(env, 24) != JNI_OK) return -2;
    jbyteArray bytes = (*env)->NewByteArray(env, (jsize)size);
    if (!bytes) goto fail;
    (*env)->SetByteArrayRegion(env, bytes, 0, (jsize)size, (const jbyte *)pem);
    if ((*env)->ExceptionCheck(env)) goto fail;
    jobject input = (*env)->NewObject(env, r->stream, r->init, bytes);
    if ((*env)->ExceptionCheck(env) || !input) goto fail;
    r->certificate = (*env)->CallObjectMethod(env, r->factory, r->cert, input);
    if ((*env)->ExceptionCheck(env) || !r->certificate) goto fail;
    if (indexed && btrcJSSESubjectIndex(env, r->certificate, hash)) goto fail;
    return 0;
fail:
    if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
    (*env)->PopLocalFrame(env, NULL);
    return -2;
}

static void *jsseOpenBundle(void *directory, const char *name, int *status) {
    int fd = openat(directory ? dirfd(directory) : AT_FDCWD, name, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) {
        *status = directory && errno == ENOENT ? 0 : -2;
        return NULL;
    }
    struct stat st;
    FILE *file = !fstat(fd, &st) && S_ISREG(st.st_mode) ? fdopen(fd, "r") : NULL;
    if (!file) { close(fd); *status = -2; }
    return file;
}

static long long jsseReadLine(void *file, char **text, size_t *capacity) {
    ssize_t size = getline(text, capacity, file);
    if (size >= 0) return size;
    return feof(file) && !ferror(file) ? -1 : -2;
}

static void jsseCloseBundle(void *file) { fclose(file); }

static void *jsseOpenRoots(const char *path, int *status) {
    DIR *directory = opendir(path);
    if (!directory && errno != ENOENT && errno != ENOTDIR) *status = -2;
    return directory;
}

static const char *jsseNextRoot(void *directory, int *status) {
    errno = 0;
    struct dirent *entry = readdir(directory);
    if (!entry && errno) *status = -2;
    return entry ? entry->d_name : NULL;
}

static void jsseCloseRoots(void *directory) { closedir(directory); }

static int jssePrepareStore(void *reader) {
    struct Reader *r = reader;
    JNIEnv *env = r->env;
    r->store = emptyStore(env);
    if (!r->store) return -2;
    jclass store = (*env)->GetObjectClass(env, r->store);
    if (!store) return -2;
    r->add = (*env)->GetMethodID(env, store, "setCertificateEntry", "(Ljava/lang/String;Ljava/security/cert/Certificate;)V");
    if (!r->add) return -2;
    jclass type = (*env)->FindClass(env, "java/security/cert/CertificateFactory");
    if (!type) return -2;
    r->factory = fromName(env, type, "(Ljava/lang/String;)Ljava/security/cert/CertificateFactory;", "X.509");
    if (!r->factory) return -2;
    r->cert = (*env)->GetMethodID(env, type, "generateCertificate", "(Ljava/io/InputStream;)Ljava/security/cert/Certificate;");
    if (!r->cert) return -2;
    r->stream = (*env)->FindClass(env, "java/io/ByteArrayInputStream");
    if (!r->stream) return -2;
    r->init = (*env)->GetMethodID(env, r->stream, "<init>", "([B)V");
    if (!r->init) return -2;
    return 0;
}

#include "JSSETrustPolicy.generated.h"

int btrcJSSETrust(JNIEnv *env, const char *bundle, const char *dirs, jobject *context) {
    struct Reader r = {.env = env};
    *context = NULL;
    if (jsseLoadRoots(&r, bundle, dirs) != 0) return TRUST_FAILED;
    *context = btrcJSSEContext(env, r.store);
    return *context ? 0 : TRUST_FAILED;
}
