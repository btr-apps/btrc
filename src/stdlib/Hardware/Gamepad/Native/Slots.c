/* btrc-native-justification: abi - storage for the slot table GamepadSlotsPolicy.btrc answers from. */
#include "Slots.h"
#include <stdlib.h>
#include <string.h>

static BtrcGamepadSlot *padStorage(void) {
    static BtrcGamepadSlot slots[BTRC_GAMEPAD_SLOTS];
    return slots;
}

static long long *padSerialCounter(void) {
    static long long lastSerial;
    return &lastSerial;
}

#include "GamepadSlotsPolicy.generated.h"

_Static_assert(PAD_CAPACITY == BTRC_GAMEPAD_SLOTS && PAD_AXES == BTRC_GAMEPAD_AXES, "gamepad slot ABI");
_Static_assert(PAD_NAME_BYTES == sizeof(((BtrcGamepadSlot *)0)->name), "gamepad name ABI");
