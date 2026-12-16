#include "../Host.h"
#include "../../Android/JNI.h"
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static HardwareBinding usb = {.lock = PTHREAD_MUTEX_INITIALIZER};

JNIEXPORT void JNICALL Java_dev_btrc_hardware_USBHost_nativeInstall(JNIEnv *env, jclass type) {
    hardwareInstall(&usb, env, type);
}

int btrcUSBHostAvailable(void) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&usb, &call);
    if (!env) return 0;
    jmethodID method = (*env)->GetStaticMethodID(env, usb.type, "available", "()Z");
    jboolean available = method && (*env)->CallStaticBooleanMethod(env, usb.type, method);
    return hardwareLeave(&call) && available;
}

char *btrcUSBHostFind(int vendor, int product) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&usb, &call);
    if (!env) return NULL;
    jmethodID method = (*env)->GetStaticMethodID(env, usb.type, "find", "(II)Ljava/lang/String;");
    jstring path = method ? (*env)->CallStaticObjectMethod(env, usb.type, method, vendor, product) : NULL;
    char *copy = NULL;
    if (!(*env)->ExceptionCheck(env) && path) {
        /* UsbDevice.getDeviceName() is the ASCII usbfs device path. */
        const char *name = (*env)->GetStringUTFChars(env, path, NULL);
        if (name) {
            copy = strdup(name);
            (*env)->ReleaseStringUTFChars(env, path, name);
        }
    }
    if (!hardwareLeave(&call)) { free(copy); return NULL; }
    return copy;
}

long long btrcUSBHostOpen(const char *location) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&usb, &call);
    if (!env) return -1;
    jmethodID method = (*env)->GetStaticMethodID(env, usb.type, "open", "(Ljava/lang/String;)Ldev/btrc/hardware/USBHost;");
    jstring path = method ? (*env)->NewStringUTF(env, location) : NULL;
    jobject local = path ? (*env)->CallStaticObjectMethod(env, usb.type, method, path) : NULL;
    jobject handle = !(*env)->ExceptionCheck(env) && local ? (*env)->NewGlobalRef(env, local) : NULL;
    if (local && !handle) {
        if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
        jmethodID close = (*env)->GetMethodID(env, usb.type, "close", "()V");
        if (close) (*env)->CallVoidMethod(env, local, close);
    }
    return hardwareLeave(&call) && handle ? (long long)(intptr_t)handle : -1;
}

void btrcUSBHostClose(long long handle) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&usb, &call);
    if (!env) return;
    jobject device = (jobject)(intptr_t)handle;
    jmethodID method = (*env)->GetMethodID(env, usb.type, "close", "()V");
    if (method) (*env)->CallVoidMethod(env, device, method);
    (*env)->DeleteGlobalRef(env, device);
    hardwareLeave(&call);
}

static int interfaceCall(long long handle, int number, const char *name) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&usb, &call);
    if (!env) return 0;
    jmethodID method = (*env)->GetMethodID(env, usb.type, name, "(I)Z");
    jboolean ok = method && (*env)->CallBooleanMethod(env, (jobject)(intptr_t)handle, method, number);
    return hardwareLeave(&call) && ok;
}

int btrcUSBHostClaim(long long handle, int number) { return interfaceCall(handle, number, "claim"); }
int btrcUSBHostUnclaim(long long handle, int number) { return interfaceCall(handle, number, "unclaim"); }

static void *usbBytes(JNIEnv *env, int length) { return (*env)->NewByteArray(env, length); }
static bool usbException(JNIEnv *env) { return (*env)->ExceptionCheck(env); }
static int usbFailure(void) { return -EIO; }
static bool usbCopyOut(JNIEnv *env, jbyteArray buffer, const unsigned char *data, int length) {
    (*env)->SetByteArrayRegion(env, buffer, 0, length, (const jbyte *)data);
    return !usbException(env);
}
static bool usbCopyIn(JNIEnv *env, jbyteArray buffer, unsigned char *data, int count) {
    (*env)->GetByteArrayRegion(env, buffer, 0, count, (jbyte *)data);
    return !usbException(env);
}
static int usbDeviceRequest(JNIEnv *env, jobject device, int type, int request, int value, int index,
                            jbyteArray buffer, int timeout) {
    jmethodID method = (*env)->GetMethodID(env, usb.type, "control", "(IIII[BI)I");
    return method ? (*env)->CallIntMethod(env, device, method, type, request, value, index, buffer, timeout) : -EIO;
}
static int usbEndpointRequest(JNIEnv *env, jobject device, int endpoint, jbyteArray buffer, int timeout) {
    jmethodID method = (*env)->GetMethodID(env, usb.type, "transfer", "(I[BI)I");
    return method ? (*env)->CallIntMethod(env, device, method, endpoint, buffer, timeout) : -EIO;
}
#include "AndroidUsbPolicy.generated.h"

static int exchange(long long handle, bool control, int type, int request, int value, int index,
                    unsigned char *data, int length, int timeout) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&usb, &call);
    if (!env) return -ENODEV;
    int count = usbExchange(env, (jobject)(intptr_t)handle, control, type, request, value, index, data, length, timeout);
    return hardwareLeave(&call) ? count : -EIO;
}

int btrcUSBHostControl(long long handle, int type, int request, int value, int index, unsigned char *data, int length, int timeout) {
    return exchange(handle, 1, type, request, value, index, data, length, timeout);
}

int btrcUSBHostTransfer(long long handle, int endpoint, unsigned char *data, int length, int timeout) {
    return exchange(handle, 0, endpoint, 0, 0, 0, data, length, timeout);
}
