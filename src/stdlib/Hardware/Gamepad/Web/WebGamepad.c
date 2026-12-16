/* The browser owns the Gamepad API snapshot. One call crosses into
 * JavaScript per controller to collect all of its button and axis values. */
#include <emscripten.h>
#include <string.h>
#include "../Native/Slots.h"

EM_JS_DEPS(btrcWebPadRuntime, "$stringToUTF8")

/* Takes the snapshot; returns how many entries it has. */
EM_JS(int, btrcWebPadSnapshot, (void), {
    var pads = null;
    try {
        if (typeof navigator !== "undefined" && navigator.getGamepads) pads = navigator.getGamepads();
    } catch (e) {}
    globalThis.__btrcGamepads = pads;
    return pads ? pads.length | 0 : 0;
})

EM_JS(int, btrcWebPadSample, (int index, char *name, int size, double *values, int *motors), {
    var pad = globalThis.__btrcGamepads[index];
    if (!pad || !pad.connected || pad.mapping !== "standard") return -1;
    stringToUTF8(String(pad.id || ""), name, size);
    var base = values >>> 3;
    var count = pad.buttons ? Math.min(18, pad.buttons.length) : 0;
    for (var i = 0; i < count; i++) {
        var entry = pad.buttons[i];
        var value = entry && typeof entry === "object" ? Number(entry.value) || 0 : Number(entry) || 0;
        HEAPF64[base + i] = entry && entry.pressed && value === 0 ? 1 : value;
    }
    for (var axis = 0; axis < 4; axis++) {
        var level = pad.axes ? Number(pad.axes[axis]) : 0;
        HEAPF64[base + 18 + axis] = isFinite(level) ? level : 0;
    }
    HEAP32[motors >>> 2] = pad.vibrationActuator && typeof pad.vibrationActuator.playEffect === "function" ? 1 : 0;
    return count;
})

/* Chrome writes "Vendor: 045e Product: 028e" into the id; Firefox starts it
 * with "045e-028e-". Field 0 is the vendor, 1 the product; 0 when the id
 * tells neither. */
EM_JS(int, btrcWebPadNumber, (int index, int field), {
    var pad = globalThis.__btrcGamepads[index];
    if (!pad)
        return 0;
    var id = String(pad.id || "");
    var found = /Vendor:[ ]*([0-9a-f]{4})[ ]+Product:[ ]*([0-9a-f]{4})/i.exec(id) || /^([0-9a-f]{4})-([0-9a-f]{4})-/i.exec(id);
    return found ? parseInt(found[field + 1], 16) : 0;
})

/* Plays or, with a zero duration, stops a dual-rumble effect. */
EM_JS(int, btrcWebPadRumble, (int index, double low, double high, int milliseconds), {
    var pads;
    try {
        pads = navigator.getGamepads();
    } catch (e) {
        return 0;
    }
    var pad = pads && pads[index];
    var motor = pad ? pad.vibrationActuator : null;
    if (!motor || typeof motor.playEffect !== "function")
        return 0;
    try {
        if (milliseconds <= 0 && typeof motor.reset === "function") {
            motor.reset();
        } else {
            var playing = motor.playEffect("dual-rumble", {
                startDelay: 0,
                duration: Math.max(0, milliseconds),
                strongMagnitude: milliseconds <= 0 ? 0 : low,
                weakMagnitude: milliseconds <= 0 ? 0 : high
            });
            if (playing && typeof playing.catch === "function")
                playing.catch(function () {});
        }
    } catch (e) {
        return 0;
    }
    return 1;
})

static int *padUsers(void) {
    static int users;
    return &users;
}

#include "WebGamepadPolicy.generated.h"
