/* btrc-native-justification: abi - XInputSetState takes its vibration record
 * through a mutable pointer, which no record-input projection admits, so one
 * adapter builds it. Windows/GamepadProvider.btrc owns every decision. */
#ifndef BTRC_STDLIB_GAMEPAD_XINPUT_H
#define BTRC_STDLIB_GAMEPAD_XINPUT_H
#include <windows.h>
#include <xinput.h>

/* Sets both motors' speeds; ERROR_SUCCESS when the port took them. */
static inline DWORD btrcXInputVibrate(DWORD port, WORD left, WORD right) {
    XINPUT_VIBRATION motors = {left, right};
    return XInputSetState(port, &motors);
}

#endif
