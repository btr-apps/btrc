/* The browser's reports for AudioDeviceWatcher: navigator.mediaDevices
 * fires devicechange when a microphone, a speaker or a headset arrives or
 * leaves. Outside a browser there are none. */
#include "../Changes/AudioChangesPrivate.h"

#ifdef __EMSCRIPTEN__
#include <emscripten.h>

EMSCRIPTEN_KEEPALIVE void btrcWebAudioDeviceChanged(void) { btrcAudioChangesReport(); }

EM_JS(int, btrcWebAudioJsWatchDevices, (int watching), {
    var devices = typeof navigator !== "undefined" ? navigator.mediaDevices : null;
    if (!devices || !devices.addEventListener)
        return 0;
    if (!Module.__btrcAudioDeviceChange)
        Module.__btrcAudioDeviceChange = function() { Module._btrcWebAudioDeviceChanged(); };
    if (watching)
        devices.addEventListener("devicechange", Module.__btrcAudioDeviceChange);
    else
        devices.removeEventListener("devicechange", Module.__btrcAudioDeviceChange);
    return 1;
});

int btrcPlatformAudioChangesStart(void) { return btrcWebAudioJsWatchDevices(1); }

void btrcPlatformAudioChangesStop(void) { btrcWebAudioJsWatchDevices(0); }
#else
int btrcPlatformAudioChangesStart(void) { return 0; }

void btrcPlatformAudioChangesStop(void) {}
#endif
