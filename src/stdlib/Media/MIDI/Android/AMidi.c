/* btrc-native-justification: hardware — AMidiDevice_fromJava needs the JNI
 * environment and a Java MidiDevice, and the ports feed the shared C MIDI queue
 * behind MidiRealtimeQueue's raw storage, neither of which btrc can project. */
/* AMidi (NDK, API level 29) for the ports and the Java MidiManager, through
 * dev.btrc.media.MidiBridge, for what only it can do: list the devices, open
 * one and say when one arrives or leaves. */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "../Native/MidiCorePrivate.h"
#include <amidi/AMidi.h>
#include <jni.h>
#include <pthread.h>
#include <stdbool.h>
#include <time.h>

static struct {
    pthread_mutex_t lock;
    JavaVM *vm;
    jclass type;
} bridge = {.lock = PTHREAD_MUTEX_INITIALIZER};
static atomic_ullong changes;

typedef struct AndroidPort {
    AMidiDevice *device;
    AMidiOutputPort *receiving; /* the device's output port: what an input reads */
    AMidiInputPort *sending;    /* the device's input port: what an output writes */
    jobject java;
    pthread_t reader;
    atomic_int stopping;
    struct BtrcMidiInputStorage *owner;
} AndroidPort;

JNIEXPORT void JNICALL Java_dev_btrc_media_MidiBridge_nativeInstall(JNIEnv *env, jclass type) {
    pthread_mutex_lock(&bridge.lock);
    if (!bridge.type && (*env)->GetJavaVM(env, &bridge.vm) == JNI_OK) bridge.type = (*env)->NewGlobalRef(env, type);
    pthread_mutex_unlock(&bridge.lock);
}

JNIEXPORT void JNICALL Java_dev_btrc_media_MidiBridge_nativeChanged(JNIEnv *env, jclass type) {
    (void)env;
    (void)type;
    atomic_fetch_add(&changes, 1);
}

/* Enters the VM from any thread; null until the activity has installed the bridge. */
static void *amEnter(bool *attached) {
    pthread_mutex_lock(&bridge.lock);
    JavaVM *vm = bridge.type ? bridge.vm : NULL;
    pthread_mutex_unlock(&bridge.lock);
    if (!vm) return NULL;
    JNIEnv *env = NULL;
    jint status = (*vm)->GetEnv(vm, (void **)&env, JNI_VERSION_1_6);
    *attached = status == JNI_EDETACHED;
    if (*attached) status = (*vm)->AttachCurrentThread(vm, &env, NULL);
    if (status != JNI_OK) return NULL;
    if ((*env)->PushLocalFrame(env, 16) != JNI_OK) {
        (*env)->ExceptionClear(env);
        if (*attached) (*vm)->DetachCurrentThread(vm);
        return NULL;
    }
    return env;
}

static bool amLeave(void *context, bool attached) {
    JNIEnv *env = context;
    bool clean = !(*env)->ExceptionCheck(env);
    if (!clean) (*env)->ExceptionClear(env);
    (*env)->PopLocalFrame(env, NULL);
    if (attached) (*bridge.vm)->DetachCurrentThread(bridge.vm);
    return clean;
}

static bool amStart(void *context) {
    JNIEnv *env = context;
    jmethodID method = (*env)->GetStaticMethodID(env, bridge.type, "start", "()Z");
    return method && (*env)->CallStaticBooleanMethod(env, bridge.type, method);
}

static void amStopNotifications(void *context) {
    JNIEnv *env = context;
    jmethodID method = (*env)->GetStaticMethodID(env, bridge.type, "stop", "()V");
    if (method) (*env)->CallStaticVoidMethod(env, bridge.type, method);
}

static void *amList(void *context, int *count) {
    JNIEnv *env = context;
    jmethodID method = (*env)->GetStaticMethodID(env, bridge.type, "list", "()[Ljava/lang/String;");
    jobjectArray list = method ? (*env)->CallStaticObjectMethod(env, bridge.type, method) : NULL;
    if (!list || (*env)->ExceptionCheck(env)) return NULL;
    *count = (*env)->GetArrayLength(env, list);
    return list;
}

static void *amOpen(void *context, int id) {
    JNIEnv *env = context;
    jmethodID method = (*env)->GetStaticMethodID(env, bridge.type, "open", "(I)Landroid/media/midi/MidiDevice;");
    jobject device = method ? (*env)->CallStaticObjectMethod(env, bridge.type, method, (jint)id) : NULL;
    return (*env)->ExceptionCheck(env) ? NULL : device;
}

static bool amRetain(void *context, void *handle, void *device) {
    JNIEnv *env = context;
    AndroidPort *port = handle;
    port->java = (*env)->NewGlobalRef(env, device);
    if (port->java) return true;
    (*env)->ExceptionClear(env);
    return false;
}

static bool amBind(void *context, void *handle) {
    AndroidPort *port = handle;
    atomic_init(&port->stopping, 0);
    return AMidiDevice_fromJava(context, port->java, &port->device) == AMEDIA_OK;
}

static void amClose(void *context, void *device) {
    JNIEnv *env = context;
    jmethodID method = (*env)->GetStaticMethodID(env, bridge.type, "close", "(Landroid/media/midi/MidiDevice;)V");
    if (method) (*env)->CallStaticVoidMethod(env, bridge.type, method, (jobject)device);
}

static void amDrop(void *context, void *device) {
    JNIEnv *env = context;
    (*env)->DeleteGlobalRef(env, device);
}

static void *amRelease(void *handle) {
    AndroidPort *port = handle;
    if (port->receiving) AMidiOutputPort_close(port->receiving);
    if (port->sending) AMidiInputPort_close(port->sending);
    if (port->device) AMidiDevice_release(port->device);
    return port->java;
}

static bool amReceivePort(void *handle, int number) {
    AndroidPort *port = handle;
    return AMidiOutputPort_open(port->device, number, &port->receiving) == AMEDIA_OK;
}

static bool amSendPort(void *handle, int number) {
    AndroidPort *port = handle;
    return AMidiInputPort_open(port->device, number, &port->sending) == AMEDIA_OK;
}

static void amStop(void *handle);
static int amReader(void *handle, void *owner);
static int amStopping(void *port);
static int amRead(void *port, unsigned char *bytes, size_t capacity, size_t *count, int64_t *stamp);
static void amIdle(void);
static int amSend(void *port, const unsigned char *bytes, size_t length);

/* Copies one string of the bridge's list and frees its local reference. */
static int amElement(void *context, void *list, int index, char *target, size_t size) {
    JNIEnv *env = context;
    jstring text = (jstring)(*env)->GetObjectArrayElement(env, list, index);
    target[0] = '\0';
    if (!text) return !(*env)->ExceptionCheck(env);
    const char *characters = (*env)->GetStringUTFChars(env, text, NULL);
    if (characters) {
        btrcMidiCopyText(target, size, characters);
        (*env)->ReleaseStringUTFChars(env, text, characters);
    }
    (*env)->DeleteLocalRef(env, text);
    return characters != NULL;
}

#include "AMidiPolicy.generated.h"

unsigned long long btrcPlatformMidiNow(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) return 0ULL;
    return midiPortTime((unsigned long long)now.tv_sec, (unsigned long long)now.tv_nsec);
}

int btrcPlatformMidiBackend(void) { return BTRC_MIDI_BACKEND_AMIDI; }
int btrcPlatformMidiVirtualPorts(void) { return 0; }
unsigned long long btrcPlatformMidiChanges(void) { return atomic_load(&changes); }

int btrcPlatformMidiStart(void) { return androidMidiStart(); }
void btrcPlatformMidiStop(void) { androidMidiStop(); }
int btrcPlatformMidiEnumerate(BtrcMidiInventory inventory) { return amRows(inventory, NULL, NULL); }

static void *readerThread(void *argument) {
    AndroidPort *port = argument;
    androidMidiRead(port, port->owner);
    return NULL;
}

static int amReader(void *handle, void *owner) {
    AndroidPort *port = handle;
    port->owner = owner;
    int status = pthread_create(&port->reader, NULL, readerThread, port);
    if (status != 0) port->owner = NULL;
    return status;
}

static int amStopping(void *port) { return atomic_load(&((AndroidPort *)port)->stopping); }

static int amRead(void *handle, unsigned char *bytes, size_t capacity, size_t *count, int64_t *stamp) {
    AndroidPort *port = handle;
    int32_t opcode = 0;
    ssize_t got = AMidiOutputPort_receive(port->receiving, &opcode, bytes, capacity, count, stamp);
    if (opcode != AMIDI_OPCODE_DATA) *count = 0;
    return got > 0;
}

static void amIdle(void) {
    struct timespec nap = {0, 1000000};
    nanosleep(&nap, NULL);
}

int btrcPlatformMidiInputOpen(struct BtrcMidiInputStorage *input, const char *id) {
    return midiPortOpen(id, 1, input, &input->row, &input->platform, sizeof(AndroidPort));
}

static void amStop(void *handle) {
    AndroidPort *port = handle;
    if (!port->owner) return; /* The open failed before a reader started. */
    atomic_store(&port->stopping, 1);
    pthread_join(port->reader, NULL);
}

void btrcPlatformMidiInputClose(struct BtrcMidiInputStorage *input) { midiPortClose(&input->platform, 1); }

/* ── output ─────────────────────────────────────────────────────────────── */

int btrcPlatformMidiOutputOpen(struct BtrcMidiOutputStorage *output, const char *id) {
    return midiPortOpen(id, 0, NULL, &output->row, &output->platform, sizeof(AndroidPort));
}

void btrcPlatformMidiOutputClose(struct BtrcMidiOutputStorage *output) { midiPortClose(&output->platform, 0); }

static int amSend(void *handle, const unsigned char *bytes, size_t length) {
    AndroidPort *port = handle;
    return AMidiInputPort_send(port->sending, bytes, length) < 0 ? -1 : 0;
}

int btrcPlatformMidiOutputSend(struct BtrcMidiOutputStorage *output, const BtrcMidiRecord *records, unsigned count,
                               int flush) {
    return midiPortSend(output->platform, records, count, flush);
}
