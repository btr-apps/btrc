/* Game controllers on Android. `Gamepads.java` watches Android's input
 * devices and hands each pad's key and joystick events to the functions
 * below on the activity's thread; Refresh copies what has arrived into the
 * slot table. A button that went down and up again between two Refreshes is
 * still shown as down in the first. */
#include "../Native/Slots.h"
#include "../../Android/JNI.h"
#include <stdatomic.h>
#include <time.h>

static HardwareBinding gamepads = {.lock = PTHREAD_MUTEX_INITIALIZER};
static pthread_mutex_t lifecycle = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static void padLock(void) { pthread_mutex_lock(&lock); }
static void padUnlock(void) { pthread_mutex_unlock(&lock); }
static int padBegin(void);
static void padEnd(void);
static int androidBattery(int device);
static int androidPlay(int device, int heavy, int light, int duration);

static struct {
    atomic_llong serial;
    atomic_int device, axes, published;
} routes[BTRC_GAMEPAD_SLOTS];

static void androidBind(int index, long long serial, int device, int axes) {
    atomic_store(&routes[index].device, device);
    atomic_store(&routes[index].axes, axes);
    atomic_store(&routes[index].serial, serial);
}

static void padUnlink(int index) { atomic_store(&routes[index].serial, 0); }

/* Only the activity writes samples. Check the serial around the routing
 * data so a recycled slot cannot receive input from its previous device. */
static long long androidRoute(int index, int device, int *axes) {
    long long serial = atomic_load(&routes[index].serial);
    if (!serial || atomic_load(&routes[index].device) != device) return 0;
    *axes = atomic_load(&routes[index].axes);
    return atomic_load(&routes[index].serial) == serial ? serial : 0;
}

static int androidSwap(int index, int page) {
    return atomic_exchange_explicit(&routes[index].published, page, memory_order_acq_rel);
}

static int androidPending(int index) {
    return atomic_load_explicit(&routes[index].published, memory_order_acquire);
}

#include "GamepadsPolicy.generated.h"
_Static_assert(PAD_CAPACITY == BTRC_GAMEPAD_SLOTS && PAD_AXES == BTRC_GAMEPAD_AXES, "gamepad slot ABI");
_Static_assert((int)PAD_LEFT_TRIGGER == (int)BTRC_PAD_LEFT_TRIGGER &&
               (int)PAD_RIGHT_TRIGGER == (int)BTRC_PAD_RIGHT_TRIGGER &&
               (int)PAD_UP == (int)BTRC_PAD_DPAD_UP && (int)PAD_DOWN == (int)BTRC_PAD_DPAD_DOWN &&
               (int)PAD_LEFT == (int)BTRC_PAD_DPAD_LEFT && (int)PAD_RIGHT == (int)BTRC_PAD_DPAD_RIGHT &&
               (int)PAD_MISC == (int)BTRC_PAD_MISC, "gamepad button ABI");
_Static_assert((int)PAD_LEFT_X == (int)BTRC_PAD_LEFT_X && (int)PAD_LEFT_Y == (int)BTRC_PAD_LEFT_Y &&
               (int)PAD_RIGHT_X == (int)BTRC_PAD_RIGHT_X && (int)PAD_RIGHT_Y == (int)BTRC_PAD_RIGHT_Y &&
               (int)PAD_LEFT_TRAVEL == (int)BTRC_PAD_LEFT_TRAVEL &&
               (int)PAD_RIGHT_TRAVEL == (int)BTRC_PAD_RIGHT_TRAVEL, "gamepad axis ABI");

static AndroidPads hub;

JNIEXPORT void JNICALL Java_dev_btrc_hardware_Gamepads_nativeInstall(JNIEnv *env, jclass type) {
    hardwareInstall(&gamepads, env, type);
}

JNIEXPORT void JNICALL Java_dev_btrc_hardware_Gamepads_nativeAttach(JNIEnv *env, jclass type, jint device, jstring name, jint vendor, jint product, jlong controls, jint axes, jboolean rumble) {
    (void)type;
    const char *text = name ? (*env)->GetStringUTFChars(env, name, NULL) : NULL;
    androidAttach(&hub, device, text, vendor, product, (unsigned long long)controls, axes, rumble != JNI_FALSE);
    if (text) (*env)->ReleaseStringUTFChars(env, name, text);
}

JNIEXPORT void JNICALL Java_dev_btrc_hardware_Gamepads_nativeDetach(JNIEnv *env, jclass type, jint device) {
    (void)env;
    (void)type;
    padDetach(&hub.roster, (uintptr_t)device);
}

JNIEXPORT void JNICALL Java_dev_btrc_hardware_Gamepads_nativeButton(JNIEnv *env, jclass type, jint device,
                                                                   jint button, jboolean down) {
    (void)env;
    (void)type;
    androidButton(&hub, device, button, down != JNI_FALSE);
}

JNIEXPORT void JNICALL Java_dev_btrc_hardware_Gamepads_nativeAxes(JNIEnv *env, jclass type, jint device,
                                                                 jfloat leftX, jfloat leftY, jfloat rightX,
                                                                 jfloat rightY, jfloat leftTrigger, jfloat rightTrigger,
                                                                 jfloat hatX, jfloat hatY) {
    (void)env;
    (void)type;
    androidAxes(&hub, device, leftX, leftY, rightX, rightY, leftTrigger, rightTrigger, hatX, hatY);
}

static int padBegin(void) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&gamepads, &call);
    if (!env) return 0;
    jmethodID method = (*env)->GetStaticMethodID(env, gamepads.type, "start", "()Z");
    jboolean answer = method && (*env)->CallStaticBooleanMethod(env, gamepads.type, method);
    return hardwareLeave(&call) && answer;
}

static void padEnd(void) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&gamepads, &call);
    if (!env) return;
    jmethodID method = (*env)->GetStaticMethodID(env, gamepads.type, "stop", "()V");
    if (method) (*env)->CallStaticVoidMethod(env, gamepads.type, method);
    hardwareLeave(&call);
}

static int androidBattery(int device) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&gamepads, &call);
    if (!env) return -1;
    jmethodID method = (*env)->GetStaticMethodID(env, gamepads.type, "battery", "(I)I");
    jint reading = method ? (*env)->CallStaticIntMethod(env, gamepads.type, method, device) : -1;
    return hardwareLeave(&call) ? reading : -1;
}

int btrcGamepadStart(void) {
    pthread_mutex_lock(&lifecycle);
    int started = androidStart(&hub);
    pthread_mutex_unlock(&lifecycle);
    return started;
}

void btrcGamepadStop(void) {
    pthread_mutex_lock(&lifecycle);
    padStop(&hub.roster);
    pthread_mutex_unlock(&lifecycle);
}

void btrcGamepadRefresh(void) {
    struct timespec now = {0};
    clock_gettime(CLOCK_MONOTONIC, &now);
    androidRefresh(&hub, (long long)now.tv_sec * 1000 + now.tv_nsec / 1000000);
}

char *btrcGamepadLayout(void) { return btrcGamepadText("InputDevice"); }

static int androidPlay(int device, int heavy, int light, int duration) {
    HardwareCall call = {0};
    JNIEnv *env = hardwareEnter(&gamepads, &call);
    if (!env) return 0;
    jmethodID method = (*env)->GetStaticMethodID(env, gamepads.type, "rumble", "(IIII)Z");
    jboolean played = method && (*env)->CallStaticBooleanMethod(env, gamepads.type, method, device, heavy, light, duration);
    return hardwareLeave(&call) && played;
}

int btrcGamepadRumble(int slot, float low, float high, int duration) {
    return androidRumble(&hub, slot, low, high, duration);
}
