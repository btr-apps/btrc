#include <windows.h>
#include <xinput.h>
#include "../Native/Slots.h"

struct XInputTimer;
struct XInputReading;

static int *padUsers(void) {
    static int users;
    return &users;
}

static struct XInputTimer *xTimers(void);
static int xRead(int index, struct XInputReading *reading);
static int xCapabilities(int index, int *rumble);
static int xBattery(int index);
static int xVibrate(int index, int left, int right);

#include "XInputPolicy.generated.h"

_Static_assert(X_PORTS == XUSER_MAX_COUNT, "XInput port count");
_Static_assert(X_WHEEL == XINPUT_DEVSUBTYPE_WHEEL && X_ARCADE == XINPUT_DEVSUBTYPE_ARCADE_STICK &&
               X_FLIGHT == XINPUT_DEVSUBTYPE_FLIGHT_STICK && X_DANCE == XINPUT_DEVSUBTYPE_DANCE_PAD &&
               X_GUITAR == XINPUT_DEVSUBTYPE_GUITAR && X_DRUM == XINPUT_DEVSUBTYPE_DRUM_KIT, "XInput subtypes");
_Static_assert(XINPUT_GAMEPAD_A == 0x1000 && XINPUT_GAMEPAD_B == 0x2000 &&
               XINPUT_GAMEPAD_X == 0x4000 && XINPUT_GAMEPAD_Y == 0x8000 &&
               XINPUT_GAMEPAD_LEFT_SHOULDER == 0x100 && XINPUT_GAMEPAD_RIGHT_SHOULDER == 0x200 &&
               XINPUT_GAMEPAD_LEFT_THUMB == 0x40 && XINPUT_GAMEPAD_RIGHT_THUMB == 0x80 &&
               XINPUT_GAMEPAD_BACK == 0x20 && XINPUT_GAMEPAD_START == 0x10 &&
               XINPUT_GAMEPAD_DPAD_UP == 1 && XINPUT_GAMEPAD_DPAD_DOWN == 2 &&
               XINPUT_GAMEPAD_DPAD_LEFT == 4 && XINPUT_GAMEPAD_DPAD_RIGHT == 8, "XInput buttons");
_Static_assert(BATTERY_LEVEL_FULL == 3 && BATTERY_LEVEL_MEDIUM == 2 && BATTERY_LEVEL_LOW == 1, "XInput battery");

static XInputTimer *xTimers(void) {
    static XInputTimer timers[X_PORTS];
    return timers;
}

static int xRead(int index, XInputReading *reading) {
    XINPUT_STATE state;
    if (XInputGetState((DWORD)index, &state) != ERROR_SUCCESS) return 0;
    XINPUT_GAMEPAD *pad = &state.Gamepad;
    *reading = (XInputReading){state.dwPacketNumber, pad->wButtons, pad->sThumbLX, pad->sThumbLY,
                              pad->sThumbRX, pad->sThumbRY, pad->bLeftTrigger, pad->bRightTrigger};
    return 1;
}

static int xCapabilities(int index, int *rumble) {
    XINPUT_CAPABILITIES caps = {0};
    if (XInputGetCapabilities((DWORD)index, XINPUT_FLAG_GAMEPAD, &caps) != ERROR_SUCCESS) return 0;
    *rumble = caps.Vibration.wLeftMotorSpeed != 0 || caps.Vibration.wRightMotorSpeed != 0;
    return caps.SubType;
}

static int xBattery(int index) {
    XINPUT_BATTERY_INFORMATION info = {0};
    if (XInputGetBatteryInformation((DWORD)index, BATTERY_DEVTYPE_GAMEPAD, &info) != ERROR_SUCCESS) return -1;
    return info.BatteryType == BATTERY_TYPE_ALKALINE || info.BatteryType == BATTERY_TYPE_NIMH ? info.BatteryLevel : -1;
}

static int xVibrate(int index, int left, int right) {
    XINPUT_VIBRATION motors = {(WORD)left, (WORD)right};
    return XInputSetState((DWORD)index, &motors) == ERROR_SUCCESS;
}
