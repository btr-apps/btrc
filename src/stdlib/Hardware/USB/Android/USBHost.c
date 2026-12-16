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

static void *usbEnter(HardwareCall *call) { return hardwareEnter(&usb, call); }
static bool usbLeave(HardwareCall *call) { return hardwareLeave(call) != 0; }
static int usbNoDevice(void) { return -ENODEV; }
static bool usbAvailable(JNIEnv *env) {
    jmethodID method = (*env)->GetStaticMethodID(env, usb.type, "available", "()Z");
    return method && (*env)->CallStaticBooleanMethod(env, usb.type, method);
}

/* UsbDevice.getDeviceName() is the ASCII usbfs device path. */
static char *usbDevicePath(JNIEnv *env, int vendor, int product) {
    jmethodID method = (*env)->GetStaticMethodID(env, usb.type, "find", "(II)Ljava/lang/String;");
    jstring path = method ? (*env)->CallStaticObjectMethod(env, usb.type, method, vendor, product) : NULL;
    if ((*env)->ExceptionCheck(env) || !path) return NULL;
    const char *name = (*env)->GetStringUTFChars(env, path, NULL);
    if (!name) return NULL;
    char *copy = strdup(name);
    (*env)->ReleaseStringUTFChars(env, path, name);
    return copy;
}

static void *usbOpenLocal(JNIEnv *env, const char *location) {
    jmethodID method = (*env)->GetStaticMethodID(env, usb.type, "open", "(Ljava/lang/String;)Ldev/btrc/hardware/USBHost;");
    jstring path = method ? (*env)->NewStringUTF(env, location) : NULL;
    return path ? (*env)->CallStaticObjectMethod(env, usb.type, method, path) : NULL;
}
static void *usbRetain(JNIEnv *env, jobject device) { return (*env)->NewGlobalRef(env, device); }
static void usbDrop(JNIEnv *env, jobject device) { (*env)->DeleteGlobalRef(env, device); }
static void usbCloseDevice(JNIEnv *env, jobject device) {
    if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
    jmethodID method = (*env)->GetMethodID(env, usb.type, "close", "()V");
    if (method) (*env)->CallVoidMethod(env, device, method);
}
static bool usbSetInterface(JNIEnv *env, jobject device, int number, const char *name) {
    jmethodID method = (*env)->GetMethodID(env, usb.type, name, "(I)Z");
    return method && (*env)->CallBooleanMethod(env, device, method, number);
}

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

int btrcUSBHostAvailable(void) {
    HardwareCall call = {0};
    return androidUsbAvailable(&call);
}
char *btrcUSBHostFind(int vendor, int product) {
    HardwareCall call = {0};
    return androidUsbFind(&call, vendor, product);
}
long long btrcUSBHostOpen(const char *location) {
    HardwareCall call = {0};
    void *device = androidUsbOpen(&call, location);
    return device ? (long long)(intptr_t)device : -1;
}
void btrcUSBHostClose(long long handle) {
    HardwareCall call = {0};
    androidUsbClose(&call, (jobject)(intptr_t)handle);
}
int btrcUSBHostClaim(long long handle, int number) {
    HardwareCall call = {0};
    return androidUsbInterface(&call, (jobject)(intptr_t)handle, number, true);
}
int btrcUSBHostUnclaim(long long handle, int number) {
    HardwareCall call = {0};
    return androidUsbInterface(&call, (jobject)(intptr_t)handle, number, false);
}
int btrcUSBHostControl(long long handle, int type, int request, int value, int index, unsigned char *data, int length, int timeout) {
    HardwareCall call = {0};
    return androidUsbExchange(&call, (jobject)(intptr_t)handle, true, type, request, value, index, data, length, timeout);
}
int btrcUSBHostTransfer(long long handle, int endpoint, unsigned char *data, int length, int timeout) {
    HardwareCall call = {0};
    return androidUsbExchange(&call, (jobject)(intptr_t)handle, false, endpoint, 0, 0, 0, data, length, timeout);
}
