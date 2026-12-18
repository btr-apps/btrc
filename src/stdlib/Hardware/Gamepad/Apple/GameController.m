/* btrc-native-justification: abi - GCController notifications, protocol-typed CoreHaptics players and checked profile subclasses have no projection in this package yet; GameControllerPolicy.btrc owns the decisions. */
/* Game controllers on macOS, iOS and iPadOS through the GameController
 * framework. The framework announces pads with notifications on the main
 * thread and keeps each pad's elements current; Refresh copies those values
 * into the slot table. Pads without the extended profile, such as a remote,
 * are left out. */
#import <CoreHaptics/CoreHaptics.h>
#import <Foundation/Foundation.h>
#import <GameController/GameController.h>
#import <TargetConditionals.h>
#include <pthread.h>
#include "../Native/Slots.h"

typedef struct {
    GCController *controller;
    CHHapticEngine *engines[2];
    id<CHHapticPatternPlayer> players[2];
} ApplePad;

@interface BTRCGamepadObserver : NSObject
- (void)connected:(NSNotification *)note;
- (void)disconnected:(NSNotification *)note;
@end

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static ApplePad pads[BTRC_GAMEPAD_SLOTS];
static BTRCGamepadObserver *observer;
static pthread_mutex_t lifecycle = PTHREAD_MUTEX_INITIALIZER;

static void padLock(void) { pthread_mutex_lock(&lock); }
static void padUnlock(void) { pthread_mutex_unlock(&lock); }
static int padBegin(void);
static void padEnd(void);
static void padUnlink(int index);
static void gcRetain(int index, void *controller);
static const char *gcName(int index);
static void gcCapture(int index, BtrcGamepadSlot *slot);
static void *gcHaptics(int index);
static void gcQuiet(int index);
static int gcDual(void *haptics);
static int gcPlay(int index, void *haptics, int motor, int separate, float strength, int milliseconds);

#include "GameControllerPolicy.generated.h"

_Static_assert(PAD_CAPACITY == BTRC_GAMEPAD_SLOTS && PAD_AXES == BTRC_GAMEPAD_AXES, "gamepad slot ABI");
static PadRoster roster;

/* Call with the lock held. */
static void gcQuiet(int slot) {
    ApplePad *pad = &pads[slot];
    for (int index = 0; index < 2; index++) {
        if (pad->players[index]) {
            [pad->players[index] stopAtTime:CHHapticTimeImmediate error:NULL];
            [pad->players[index] release];
            pad->players[index] = nil;
        }
    }
}

/* Call with the lock held. */
static void padUnlink(int slot) {
    ApplePad *pad = &pads[slot];
    gcQuiet(slot);
    for (int index = 0; index < 2; index++) {
        if (pad->engines[index]) {
            [pad->engines[index] stopWithCompletionHandler:nil];
            [pad->engines[index] release];
            pad->engines[index] = nil;
        }
    }
    [pad->controller release];
    pad->controller = nil;
}

static void gcRetain(int index, void *controller) {
    pads[index].controller = [(GCController *)controller retain];
}

static void attach(GCController *controller) {
    if (controller.extendedGamepad) gcAttach(&roster, controller);
}

@implementation BTRCGamepadObserver
- (void)connected:(NSNotification *)note {
    id object = note.object;
    if ([object isKindOfClass:[GCController class]]) attach(object);
}

- (void)disconnected:(NSNotification *)note {
    id object = note.object;
    if ([object isKindOfClass:[GCController class]]) padDetach(&roster, (uintptr_t)object);
}
@end

static void button(GCControllerButtonInput *input, int number, BtrcGamepadSlot *slot) {
    if (input) gcDigital(slot, number, input.isPressed);
}

static void trigger(GCControllerButtonInput *input, int number, int axis, BtrcGamepadSlot *slot) {
    if (input) gcTrigger(slot, number, axis, input.value);
}

static void stick(GCControllerDirectionPad *input, int x, int y, BtrcGamepadSlot *slot) {
    if (input) gcStick(slot, x, y, input.xAxis.value, input.yAxis.value);
}

static const char *gcName(int index) {
    GCController *controller = pads[index].controller;
    NSString *name = controller.vendorName;
    if (!name) name = controller.productCategory;
    return name.UTF8String;
}

static void gcCapture(int index, BtrcGamepadSlot *slot) {
    GCController *controller = pads[index].controller;
    GCExtendedGamepad *profile = controller.extendedGamepad;
    button(profile.buttonA, BTRC_PAD_SOUTH, slot);
    button(profile.buttonB, BTRC_PAD_EAST, slot);
    button(profile.buttonX, BTRC_PAD_WEST, slot);
    button(profile.buttonY, BTRC_PAD_NORTH, slot);
    button(profile.leftShoulder, BTRC_PAD_LEFT_SHOULDER, slot);
    button(profile.rightShoulder, BTRC_PAD_RIGHT_SHOULDER, slot);
    trigger(profile.leftTrigger, BTRC_PAD_LEFT_TRIGGER, BTRC_PAD_LEFT_TRAVEL, slot);
    trigger(profile.rightTrigger, BTRC_PAD_RIGHT_TRIGGER, BTRC_PAD_RIGHT_TRAVEL, slot);
    button(profile.buttonOptions, BTRC_PAD_BACK, slot);
    button(profile.buttonMenu, BTRC_PAD_START, slot);
    button(profile.buttonHome, BTRC_PAD_GUIDE, slot);
    button(profile.leftThumbstickButton, BTRC_PAD_LEFT_STICK, slot);
    button(profile.rightThumbstickButton, BTRC_PAD_RIGHT_STICK, slot);
    button(profile.dpad.up, BTRC_PAD_DPAD_UP, slot);
    button(profile.dpad.down, BTRC_PAD_DPAD_DOWN, slot);
    button(profile.dpad.left, BTRC_PAD_DPAD_LEFT, slot);
    button(profile.dpad.right, BTRC_PAD_DPAD_RIGHT, slot);
    stick(profile.leftThumbstick, BTRC_PAD_LEFT_X, BTRC_PAD_LEFT_Y, slot);
    stick(profile.rightThumbstick, BTRC_PAD_RIGHT_X, BTRC_PAD_RIGHT_Y, slot);
    if ([profile isKindOfClass:[GCXboxGamepad class]]) {
        /* Elite paddles P1 to P4: upper right, lower right, upper left, lower left. */
        GCXboxGamepad *xbox = (GCXboxGamepad *)profile;
        button(xbox.buttonShare, BTRC_PAD_MISC, slot);
        button(xbox.paddleButton1, BTRC_PAD_RIGHT_GRIP_UPPER, slot);
        button(xbox.paddleButton2, BTRC_PAD_RIGHT_GRIP_LOWER, slot);
        button(xbox.paddleButton3, BTRC_PAD_LEFT_GRIP_UPPER, slot);
        button(xbox.paddleButton4, BTRC_PAD_LEFT_GRIP_LOWER, slot);
    } else if ([profile isKindOfClass:[GCDualSenseGamepad class]]) {
        button(((GCDualSenseGamepad *)profile).touchpadButton, BTRC_PAD_TOUCHPAD, slot);
    } else if ([profile isKindOfClass:[GCDualShockGamepad class]]) {
        button(((GCDualShockGamepad *)profile).touchpadButton, BTRC_PAD_TOUCHPAD, slot);
    }
    GCDeviceBattery *battery = controller.battery;
    if (battery) {
        GCDeviceBatteryState state = battery.batteryState;
        int status = state == GCDeviceBatteryStateDischarging ? 1 : state == GCDeviceBatteryStateCharging ? 2 :
                     state == GCDeviceBatteryStateFull ? 3 : 0;
        gcBattery(slot, battery.batteryLevel, status);
    }
}

/* GameController posts its notifications on the main queue. A program with
 * no run loop of its own never drains that queue, so drain it here when the
 * caller is the main thread and its run loop is not already running. */
static void drain(void) {
    if (![NSThread isMainThread]) return;
    CFStringRef mode = CFRunLoopCopyCurrentMode(CFRunLoopGetMain());
    if (mode) {
        CFRelease(mode);
        return;
    }
    for (int turn = 0; turn < 16; turn++) {
        if (CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0, true) != kCFRunLoopRunHandledSource) break;
    }
}

static int padBegin(void) {
    observer = [[BTRCGamepadObserver alloc] init];
    if (!observer) return 0;
    NSNotificationCenter *center = [NSNotificationCenter defaultCenter];
    [center addObserver:observer selector:@selector(connected:) name:GCControllerDidConnectNotification object:nil];
    [center addObserver:observer selector:@selector(disconnected:) name:GCControllerDidDisconnectNotification object:nil];
#if TARGET_OS_OSX
    GCController.shouldMonitorBackgroundEvents = YES;
#endif
    for (GCController *controller in [GCController controllers]) attach(controller);
    return 1;
}

static void padEnd(void) {
    if (!observer) return;
    [[NSNotificationCenter defaultCenter] removeObserver:observer];
    [observer release];
    observer = nil;
}

int btrcGamepadStart(void) {
    @autoreleasepool {
        pthread_mutex_lock(&lifecycle);
        int started = padStart(&roster);
        pthread_mutex_unlock(&lifecycle);
        return started;
    }
}

void btrcGamepadStop(void) {
    @autoreleasepool {
        pthread_mutex_lock(&lifecycle);
        padStop(&roster);
        pthread_mutex_unlock(&lifecycle);
    }
}

void btrcGamepadRefresh(void) {
    @autoreleasepool {
        drain();
        gcRefresh(&roster);
    }
}

char *btrcGamepadLayout(void) { return btrcGamepadText("GameController"); }

static void *gcHaptics(int index) { return pads[index].controller.haptics; }

static int gcDual(void *handle) {
    NSSet<GCHapticsLocality> *places = ((GCDeviceHaptics *)handle).supportedLocalities;
    return [places containsObject:GCHapticsLocalityLeftHandle] && [places containsObject:GCHapticsLocalityRightHandle];
}

static int gcPlay(int slot, void *handle, int index, int separate, float strength, int milliseconds) {
    ApplePad *pad = &pads[slot];
    GCDeviceHaptics *haptics = handle;
    GCHapticsLocality place = !separate ? GCHapticsLocalityDefault :
                              index == 0 ? GCHapticsLocalityLeftHandle : GCHapticsLocalityRightHandle;
    if (!pad->engines[index]) {
        CHHapticEngine *engine = [haptics createEngineWithLocality:place];
        if (!engine) return 0;
        pad->engines[index] = [engine retain];
    }
    CHHapticEngine *engine = pad->engines[index];
    NSError *error = nil;
    if (![engine startAndReturnError:&error]) {
        [engine release];
        pad->engines[index] = nil;
        return 0;
    }
    CHHapticEventParameter *intensity = [[[CHHapticEventParameter alloc] initWithParameterID:CHHapticEventParameterIDHapticIntensity value:strength] autorelease];
    CHHapticEvent *event = [[[CHHapticEvent alloc] initWithEventType:CHHapticEventTypeHapticContinuous parameters:@[intensity] relativeTime:0 duration:milliseconds / 1000.0] autorelease];
    CHHapticPattern *pattern = [[[CHHapticPattern alloc] initWithEvents:@[event] parameters:@[] error:&error] autorelease];
    if (!pattern) return 0;
    id<CHHapticPatternPlayer> player = [engine createPlayerWithPattern:pattern error:&error];
    if (!player || ![player startAtTime:CHHapticTimeImmediate error:&error]) return 0;
    pad->players[index] = [player retain];
    return 1;
}

int btrcGamepadRumble(int slot, float low, float high, int milliseconds) {
    @autoreleasepool {
        return gcRequest(&roster, slot, low, high, milliseconds);
    }
}
