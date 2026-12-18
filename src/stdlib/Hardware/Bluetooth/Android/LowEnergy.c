/* btrc-native-justification: hardware — LowEnergy.btrc binds LE.h on every target with no provider seam, so Android's LE CoC channels stay a C implementation of LE.h until LowEnergy gains a provider (btr-apps/btrc#412). */
#include "../LE.h"
#include "../Posix/LEPoll.h"
#include "../../Android/JNI.h"
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "../Native/AddressPolicy.generated.h"

typedef struct { jobject object; int fd; } Endpoint;
static HardwareBinding le = {.lock = PTHREAD_MUTEX_INITIALIZER};

JNIEXPORT void JNICALL Java_dev_btrc_hardware_BluetoothLE_nativeInstall(JNIEnv *env, jclass type) {
    hardwareInstall(&le, env, type);
}

static void closeObject(JNIEnv *env, jobject object) {
    if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
    jmethodID close = (*env)->GetMethodID(env, le.type, "close", "()V");
    if (close) (*env)->CallVoidMethod(env, object, close);
}

static long long take(JNIEnv *env, jobject object, int *psm) {
    if (!object || (*env)->ExceptionCheck(env)) return -1;
    Endpoint *entry = calloc(1, sizeof(*entry));
    if (!entry) { closeObject(env, object); return -1; }
    entry->fd = -1;
    entry->object = (*env)->NewGlobalRef(env, object);
    jmethodID method = entry->object ? (*env)->GetMethodID(env, le.type, psm ? "psm" : "takeDescriptor", "()I") : NULL;
    int result = method ? (*env)->CallIntMethod(env, object, method) : -1;
    if (!(*env)->ExceptionCheck(env) && result >= 0) {
        if (psm) *psm = result;
        else entry->fd = result;
        if (psm || fcntl(entry->fd, F_SETFL, O_NONBLOCK) == 0) return (long long)(intptr_t)entry;
    }
    closeObject(env, object);
    if (entry->object) (*env)->DeleteGlobalRef(env, entry->object);
    if (entry->fd >= 0) close(entry->fd);
    free(entry); return -1;
}

int btrcLEAvailable(void) {
    HardwareCall call = {0}; JNIEnv *env = hardwareEnter(&le, &call);
    if (!env) return 0;
    jmethodID method = (*env)->GetStaticMethodID(env, le.type, "available", "()Z");
    int ok = method && (*env)->CallStaticBooleanMethod(env, le.type, method);
    return hardwareLeave(&call) && ok;
}

long long btrcLEConnect(const char *peer, int psm, int encryption, int timeout) {
    unsigned char address[6];
    if (!btParseAddress(peer, address)) return -1;
    HardwareCall call = {0}; JNIEnv *env = hardwareEnter(&le, &call);
    if (!env) return -1;
    jmethodID method = (*env)->GetStaticMethodID(env, le.type, "connect", "(Ljava/lang/String;IZI)Ldev/btrc/hardware/BluetoothLE;");
    jstring name = method ? (*env)->NewStringUTF(env, peer) : NULL;
    jobject object = name ? (*env)->CallStaticObjectMethod(env, le.type, method, name, psm, (jboolean)encryption, timeout) : NULL;
    long long result = take(env, object, NULL);
    return hardwareLeave(&call) ? result : -1;
}

long long btrcLEListen(int encryption, int timeout, int *psm) {
    (void)timeout;
    HardwareCall call = {0}; JNIEnv *env = hardwareEnter(&le, &call);
    if (!env) return -1;
    jmethodID method = (*env)->GetStaticMethodID(env, le.type, "listen", "(Z)Ldev/btrc/hardware/BluetoothLE;");
    jobject object = method ? (*env)->CallStaticObjectMethod(env, le.type, method, (jboolean)encryption) : NULL;
    long long result = take(env, object, psm);
    return hardwareLeave(&call) ? result : -1;
}

long long btrcLEAccept(long long handle, int timeout) {
    Endpoint *entry = (Endpoint *)(intptr_t)handle;
    HardwareCall call = {0}; JNIEnv *env = hardwareEnter(&le, &call);
    if (!env) return -1;
    jmethodID method = (*env)->GetMethodID(env, le.type, "accept", "(I)Ldev/btrc/hardware/BluetoothLE;");
    jobject object = method ? (*env)->CallObjectMethod(env, entry->object, method, timeout) : NULL;
    long long result = take(env, object, NULL);
    return hardwareLeave(&call) ? result : -1;
}

char *btrcLEPeer(long long handle) {
    Endpoint *entry = (Endpoint *)(intptr_t)handle;
    HardwareCall call = {0}; JNIEnv *env = hardwareEnter(&le, &call);
    if (!env) return NULL;
    jmethodID method = (*env)->GetMethodID(env, le.type, "peer", "()Ljava/lang/String;");
    jstring name = method ? (*env)->CallObjectMethod(env, entry->object, method) : NULL;
    char *copy = NULL;
    if (name && !(*env)->ExceptionCheck(env)) {
        const char *ascii = (*env)->GetStringUTFChars(env, name, NULL);
        if (ascii) { copy = strdup(ascii); (*env)->ReleaseStringUTFChars(env, name, ascii); }
    }
    if (!hardwareLeave(&call)) { free(copy); return NULL; }
    return copy;
}

int btrcLERead(long long handle, unsigned char *data, int capacity, int timeout) {
    return leTransfer(((Endpoint *)(intptr_t)handle)->fd, false, data, capacity, timeout);
}

int btrcLEWrite(long long handle, unsigned char *data, int length, int timeout) {
    return leTransfer(((Endpoint *)(intptr_t)handle)->fd, true, data, length, timeout);
}

void btrcLEClose(long long handle) {
    Endpoint *entry = (Endpoint *)(intptr_t)handle;
    if (entry->fd >= 0) close(entry->fd);
    HardwareCall call = {0}; JNIEnv *env = hardwareEnter(&le, &call);
    if (env) { closeObject(env, entry->object); (*env)->DeleteGlobalRef(env, entry->object); hardwareLeave(&call); }
    free(entry);
}
